"""Error-aware "Export Logs" archive for ok-spa.

Replaces ``ok.util.log_export.build_log_archive`` (ok-script 3.0.31) with
the same call contract and result fields.  The stock exporter walks ``logs/``
first and treats every file there as log text, so binary files stored under
``logs/`` (MCP observations, probe captures, ...) spend the 20 MB budget and
push the screenshots out of the zip; it also drops everything older than 24
hours.  Development tooling also keeps scratch files under ``logs/`` (probe
scripts, notes, patch archives, extracted copies of older exports), which the
stock exporter happily packs as "logs".  Here the order is:

1. task error screenshots (``<image folder>/error/``): newest first, age
   ignored, up to half of the size limit and at most
   ``ERROR_SCREENSHOT_LIMIT`` files (the newest one is kept even if it alone
   exceeds that share, as long as it fits in the archive);
2. text logs: newest first, tail kept, deflated, cut to the newest lines when
   needed.  Only real text files are considered (``LOG_TEXT_SUFFIXES`` and
   their rotated copies); scripts, notes, archives, caches and extracted
   copies of older exports under the log folders are ignored;
3. other recent images from the image folders;
4. image captures found under log folders (MCP observations, ...), with
   whatever budget is left.

The manifest lists the error screenshots that were included.

The adapter targets ok-script 3.0.31 exactly.  Before replacing the framework
builder, :func:`log_export_contract_issues` compares the installed version,
the mirrored budget constants and ``build_log_archive``'s parameter list and
defaults with what this module was written against; on any mismatch
``install_log_export`` logs the reason and leaves the stock exporter in place
(removal condition: delete this module's installer once upstream ships the
classification/priority fix tracked by the U5 draft).
"""

from __future__ import annotations

import inspect
import os
import re
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from ok import Logger

from src.compat.ok_script.executor_contract import (
    EXPECTED_OK_SCRIPT_VERSION,
    installed_ok_script_version,
)
from src.error_artifacts import ERROR_SCREENSHOT_SUBDIR

logger = Logger.get_logger(__name__)

# Mirrored from ok.util.log_export (ok-script 3.0.31) so the budget rules stay
# the ones the framework's diagnostics page was written for.
DEFAULT_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_AGE_SECONDS = 24 * 60 * 60
COMPRESS_LEVEL = 6
MAX_LOG_READ_BYTES = 200 * 1024 * 1024
MANIFEST_RESERVE = 16 * 1024
# Image captures: stored uncompressed in the zip (also used for the "recent
# images" and "images found under logs/" buckets).
CAPTURE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif'}
# Everything that is stored rather than deflated; archives and videos only
# matter as a compression choice, they are never taken from the log folders.
STORED_SUFFIXES = CAPTURE_SUFFIXES | {'.zip', '.7z', '.mp4'}
# Text files that can legitimately be a log or a structured diagnostic dump.
# Anything else under logs/ is development scratch, not a log.
LOG_TEXT_SUFFIXES = {'.log', '.txt', '.jsonl', '.json', '.csv', '.err', '.out'}
# Rotated logs: ``ok-script.2026-12-18.log`` keeps the suffix, while numeric
# rotations (``ok-spa-diagnostics.jsonl.1``) and the legacy ok-script naming
# (``ok-script.log.2026-12-18``) end in a counter or a date.
_ROTATED_LOG_NAME = re.compile(
    r'\.(?:log|txt|jsonl|json|csv|err|out)\.(?:\d+|\d{4}-\d{2}-\d{2})$', re.IGNORECASE
)
# Subfolders that never hold runtime logs: caches, dependency trees and
# copies of the runtime ``logs``/``screenshots`` folders.
_SKIPPED_LOG_DIRS = {
    '.git', '.hg', '.svn', '.venv', 'venv', '__pycache__', 'node_modules', 'logs', 'screenshots',
}
MANIFEST_NAME = 'export_info.txt'

ERROR_SCREENSHOT_LIMIT = 8
# Share of the size limit that error screenshots may use before logs and
# ordinary screenshots get their turn.
ERROR_SCREENSHOT_SHARE = 2

_INSTALL_MARKER = '_ok_spa_error_aware_log_export'

# The stock module surface this adapter mirrors (ok-script 3.0.31).  A change
# here means the copy below may no longer match the framework's exporter.
FRAMEWORK_CONSTANTS = {
    'DEFAULT_MAX_BYTES': DEFAULT_MAX_BYTES,
    'DEFAULT_MAX_AGE_SECONDS': DEFAULT_MAX_AGE_SECONDS,
    'COMPRESS_LEVEL': COMPRESS_LEVEL,
    'MAX_LOG_READ_BYTES': MAX_LOG_READ_BYTES,
    'MANIFEST_RESERVE': MANIFEST_RESERVE,
    'STORED_SUFFIXES': STORED_SUFFIXES,
    'MANIFEST_NAME': MANIFEST_NAME,
}
# (parameter name, default) of ok.util.log_export.build_log_archive.
FRAMEWORK_BUILDER_PARAMETERS = (
    ('zip_path', inspect.Parameter.empty),
    ('log_folders', inspect.Parameter.empty),
    ('image_folders', inspect.Parameter.empty),
    ('max_bytes', DEFAULT_MAX_BYTES),
    ('max_age_seconds', DEFAULT_MAX_AGE_SECONDS),
    ('now', None),
    ('info_lines', ()),
)
_MISSING = object()


def log_export_contract_issues(module=None):
    """Return every mismatch between the framework log exporter and this adapter.

    ``module`` defaults to the installed ``ok.util.log_export``; tests may pass
    a stand-in.  An empty list means :func:`install_log_export` may replace
    ``build_log_archive`` safely.
    """

    issues = []
    version = installed_ok_script_version()
    if version != EXPECTED_OK_SCRIPT_VERSION:
        issues.append(
            f'installed ok-script {version or "unknown"} does not match supported '
            f'{EXPECTED_OK_SCRIPT_VERSION}'
        )
    if module is None:
        import ok.util.log_export as module

    for name, expected in FRAMEWORK_CONSTANTS.items():
        actual = getattr(module, name, _MISSING)
        if actual is _MISSING:
            issues.append(f'ok.util.log_export.{name} is missing')
        elif actual != expected:
            issues.append(
                f'ok.util.log_export.{name} changed: expected {expected!r}, found {actual!r}'
            )

    builder = getattr(module, 'build_log_archive', None)
    if not callable(builder):
        issues.append('ok.util.log_export.build_log_archive is missing or not callable')
        return issues
    try:
        parameters = list(inspect.signature(builder).parameters.values())
    except (TypeError, ValueError) as exc:
        issues.append(f'ok.util.log_export.build_log_archive signature cannot be read: {exc}')
        return issues
    names = [parameter.name for parameter in parameters]
    expected_names = [name for name, _default in FRAMEWORK_BUILDER_PARAMETERS]
    if names != expected_names:
        issues.append(
            'ok.util.log_export.build_log_archive parameters changed: '
            f'expected {expected_names}, found {names}'
        )
        return issues
    for parameter, (name, default) in zip(parameters, FRAMEWORK_BUILDER_PARAMETERS):
        if parameter.kind is not inspect.Parameter.POSITIONAL_OR_KEYWORD:
            issues.append(
                f'ok.util.log_export.build_log_archive parameter {name!r} is no longer '
                'positional-or-keyword'
            )
            continue
        if default is inspect.Parameter.empty:
            if parameter.default is not inspect.Parameter.empty:
                issues.append(
                    f'ok.util.log_export.build_log_archive parameter {name!r} should be required'
                )
        elif parameter.default != default:
            issues.append(
                f'ok.util.log_export.build_log_archive default for {name!r} changed: '
                f'expected {default!r}, found {parameter.default!r}'
            )
    return issues


@dataclass
class ExportResult:
    path: Path
    included: list = field(default_factory=list)
    truncated: list = field(default_factory=list)
    skipped_too_large: list = field(default_factory=list)
    skipped_old: int = 0
    size: int = 0


def _entry_overhead(arcname: str) -> int:
    # Local header (30) + central directory record (46), each with the name,
    # plus room for a data descriptor and extra fields.
    return 30 + 46 + 2 * len(arcname.encode('utf-8')) + 64


def _deflated_size(data: bytes) -> int:
    compressor = zlib.compressobj(COMPRESS_LEVEL, zlib.DEFLATED, -15)
    return len(compressor.compress(data)) + len(compressor.flush())


def _is_log_text(path: Path) -> bool:
    """True for runtime logs, structured diagnostics and their rotations."""

    if path.suffix.lower() in LOG_TEXT_SUFFIXES:
        return True
    return bool(_ROTATED_LOG_NAME.search(path.name))


def _skip_log_dir(path: Path) -> bool:
    """True for caches, dependency trees and extracted copies of older exports."""

    name = path.name.lower()
    if name.startswith('.') or name in _SKIPPED_LOG_DIRS:
        return True
    try:
        # A previous export unpacked under logs/ (analysis_*/...) has the
        # manifest at its root; never re-export those nested copies.
        return (path / 'export_info.txt').is_file()
    except OSError:
        return False


def _scan(folders, prune=None):
    """Yield ``(mtime, path, arcname, in_error_subdir)`` for files under ``folders``.

    ``folders`` are ``(folder, name_in_archive)`` pairs; duplicates (resolved
    paths) are yielded once per call, like the framework's ``_recent_files``.
    ``prune``, when given, receives every subdirectory and skips it (with its
    whole subtree) when it returns true.
    """

    seen = set()
    for folder, arc_root in folders:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(folder):
            current = Path(dirpath)
            if prune is not None:
                dirnames[:] = [name for name in dirnames if not prune(current / name)]
            for name in filenames:
                path = current / name
                try:
                    if not path.is_file():
                        continue
                    resolved = path.resolve()
                    if resolved in seen:
                        continue
                    seen.add(resolved)
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                relative = path.relative_to(folder)
                arcname = (Path(arc_root) / relative).as_posix()
                is_error = (
                    len(relative.parts) > 1 and relative.parts[0] == ERROR_SCREENSHOT_SUBDIR
                )
                yield mtime, path, arcname, is_error


def _group_error_files(error_files):
    """Group an error image with its same-stem JSON sidecar as one failure."""
    images = {}
    for item in error_files:
        _mtime, path, _arcname = item
        if path.suffix.lower() in CAPTURE_SUFFIXES:
            images[(path.parent, path.stem)] = item
    consumed = set()
    groups = []
    for item in error_files:
        _mtime, path, _arcname = item
        if path in consumed:
            continue
        members = [item]
        consumed.add(path)
        if path.suffix.lower() == ".json":
            image = images.get((path.parent, path.stem))
            if image is not None and image[1] not in consumed:
                members.insert(0, image)
                consumed.add(image[1])
        groups.append((max(member[0] for member in members), members))
    groups.sort(key=lambda group: group[0], reverse=True)
    return groups


def _read_tail(path: Path, limit: int):
    """The last ``limit`` bytes of ``path``, starting at a line, and whether it was cut."""

    with path.open('rb') as file:
        file.seek(0, os.SEEK_END)
        size = file.tell()
        start = max(0, size - limit)
        file.seek(start)
        data = file.read(size - start)
    if start > 0:
        newline = data.find(b'\n')
        data = data[newline + 1:] if newline >= 0 else data
    return data, start > 0


def _fit_text(data: bytes, budget: int):
    """``data``, or its newest lines, deflating to at most ``budget`` bytes; ``None`` if nothing fits."""

    cut = False
    for _attempt in range(8):
        compressed = _deflated_size(data)
        if compressed <= budget:
            return data, cut
        keep = int(len(data) * budget / compressed * 0.9)
        if keep <= 0:
            return None, cut
        data = data[-keep:]
        newline = data.find(b'\n')
        if 0 <= newline < len(data) - 1:
            data = data[newline + 1:]
        cut = True
    return None, cut


def build_log_archive(zip_path, log_folders, image_folders, max_bytes: int = DEFAULT_MAX_BYTES,
                      max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS, now: float = None,
                      info_lines=()) -> ExportResult:
    """Write error screenshots, recent logs and images to ``zip_path`` within ``max_bytes``.

    ``log_folders`` and ``image_folders`` are ``(folder, name_in_archive)`` pairs.
    """

    zip_path = Path(zip_path)
    now = time.time() if now is None else now
    cutoff = now - max_age_seconds
    result = ExportResult(zip_path)
    try:
        from src.diagnostics_export import diagnostic_documents

        diagnostic_entries = diagnostic_documents()
    except Exception:
        # Diagnostics are additive: never let them prevent the log export.
        diagnostic_entries = []
    diagnostic_cost = sum(
        _deflated_size(data) + _entry_overhead(name) for name, data in diagnostic_entries
    )
    budget = max_bytes - MANIFEST_RESERVE - 22 - diagnostic_cost  # 22: end of central directory record
    used = 0
    error_budget = max(0, max_bytes // ERROR_SCREENSHOT_SHARE)

    error_files, log_files, recent_images, leftover_binaries = [], [], [], []
    for mtime, path, arcname, is_error in _scan(image_folders):
        if is_error:
            # Error screenshots are kept regardless of age and never counted as old.
            error_files.append((mtime, path, arcname))
        elif mtime < cutoff:
            result.skipped_old += 1
        else:
            recent_images.append((mtime, path, arcname))
    for mtime, path, arcname, _is_error in _scan(log_folders, prune=_skip_log_dir):
        if _is_log_text(path):
            bucket = log_files
        elif path.suffix.lower() in CAPTURE_SUFFIXES:
            # Image captures that happen to live under logs/ are not log text;
            # they must not spend the text budget ahead of the screenshots.
            bucket = leftover_binaries
        else:
            # Scripts, notes, archives, caches and other development scratch
            # under logs/ are never part of a log archive.
            continue
        if mtime < cutoff:
            result.skipped_old += 1
        else:
            bucket.append((mtime, path, arcname))
    for bucket in (error_files, log_files, recent_images, leftover_binaries):
        bucket.sort(key=lambda item: item[0], reverse=True)

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = zip_path.with_name(zip_path.name + '.part')
    error_included = []
    error_group_count = 0
    try:
        with zipfile.ZipFile(tmp_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=COMPRESS_LEVEL) as archive:
            for _mtime, members in _group_error_files(error_files):
                if error_group_count >= ERROR_SCREENSHOT_LIMIT:
                    result.skipped_too_large.extend(arcname for _m, _p, arcname in members)
                    continue
                costs = []
                for _member_mtime, path, arcname in members:
                    try:
                        size = path.stat().st_size
                    except OSError:
                        size = None
                    costs.append(size + _entry_overhead(arcname) if size is not None else None)
                total_cost = sum(cost for cost in costs if cost is not None)
                if any(cost is None for cost in costs):
                    result.skipped_too_large.extend(arcname for _m, _p, arcname in members)
                    continue
                if used + total_cost > budget or (
                    error_group_count and used + total_cost > error_budget
                ):
                    result.skipped_too_large.extend(arcname for _m, _p, arcname in members)
                    continue
                written = []
                for _member_mtime, path, arcname in members:
                    stored = path.suffix.lower() in STORED_SUFFIXES
                    try:
                        archive.write(path, arcname,
                                      compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
                    except OSError:
                        continue
                    written.append(arcname)
                if not written:
                    continue
                for arcname in written:
                    used += archive.getinfo(arcname).compress_size + _entry_overhead(arcname)
                    result.included.append(arcname)
                    error_included.append(arcname)
                error_group_count += 1

            for _mtime, path, arcname in log_files:
                remaining = budget - used - _entry_overhead(arcname)
                if remaining <= 0:
                    result.skipped_too_large.append(arcname)
                    continue
                try:
                    data, cut = _read_tail(path, MAX_LOG_READ_BYTES)
                except OSError:
                    continue
                data, fit_cut = _fit_text(data, remaining)
                if data is None:
                    result.skipped_too_large.append(arcname)
                    continue
                info = zipfile.ZipInfo.from_file(path, arcname)
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data, compresslevel=COMPRESS_LEVEL)
                used += info.compress_size + _entry_overhead(arcname)
                result.included.append(arcname)
                if cut or fit_cut:
                    result.truncated.append(arcname)

            for _mtime, path, arcname in (*recent_images, *leftover_binaries):
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                stored = path.suffix.lower() in STORED_SUFFIXES
                # Deflated size is unknown before writing; the file size bounds it.
                cost = size + _entry_overhead(arcname)
                if used + cost > budget:
                    result.skipped_too_large.append(arcname)
                    continue
                try:
                    archive.write(path, arcname,
                                  compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
                except OSError:
                    continue
                used += archive.getinfo(arcname).compress_size + _entry_overhead(arcname)
                result.included.append(arcname)

            for name, data in diagnostic_entries:
                info = zipfile.ZipInfo(name, date_time=time.localtime(now)[:6])
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data, compresslevel=COMPRESS_LEVEL)
                used += info.compress_size + _entry_overhead(name)
                result.included.append(name)

            manifest = [
                *info_lines,
                f'exported: {time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))}',
                f'window: files modified in the last {max_age_seconds / 3600:g} hours',
                'error screenshots: always included regardless of age, newest first',
                f'size limit: {max_bytes} bytes',
                f'included: {len(result.included)}',
                f'older files left out: {result.skipped_old}',
                f'left out for size: {len(result.skipped_too_large)}',
            ]
            if diagnostic_entries:
                manifest.append('diagnostics: ' + ', '.join(name for name, _data in diagnostic_entries))
            for arcname in error_included:
                if Path(arcname).suffix.lower() in CAPTURE_SUFFIXES:
                    manifest.append(f'error screenshot: {arcname}')
                else:
                    manifest.append(f'error diagnostic: {arcname}')
            if result.truncated:
                manifest.append('cut to newest lines: ' + ', '.join(result.truncated))
            manifest_data = ('\n'.join(manifest) + '\n').encode('utf-8')
            if len(manifest_data) > MANIFEST_RESERVE - 512:
                manifest_data = manifest_data[:MANIFEST_RESERVE - 512]
            archive.writestr(MANIFEST_NAME, manifest_data)
        os.replace(tmp_path, zip_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    result.size = zip_path.stat().st_size
    return result


def install_log_export():
    """Make ok-script's "Export Logs" use :func:`build_log_archive`.

    Idempotent; returns ``True`` when the adapter is (already) installed and
    ``False`` when the ok-script 3.0.31 contract does not match (the stock
    exporter then stays untouched and the reason is logged).
    """
    import ok.util.log_export as framework_export

    current = getattr(framework_export, 'build_log_archive', None)
    if current is build_log_archive or getattr(current, _INSTALL_MARKER, False):
        return True
    issues = log_export_contract_issues(framework_export)
    if issues:
        logger.error(
            'error-aware log export not installed; ok-script 3.0.31 contract mismatch: '
            + '; '.join(issues)
        )
        return False
    setattr(build_log_archive, _INSTALL_MARKER, True)
    framework_export.build_log_archive = build_log_archive
    return True
