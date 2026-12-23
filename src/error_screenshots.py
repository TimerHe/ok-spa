"""Keep the screenshot taken when a task stops with an error, and say where it is.

ok-script 3.0.31 already emits an error screenshot (``error/<Task>_<Error>``)
when a task raises, but it is written asynchronously by the screenshot worker:
if the app is closed right after the failure the image can be lost, and
nothing in ``ok-script.log`` links the failure to the file.  The stock cleanup
also clears the whole screenshot folder once it grows past 300 MB or in debug
mode, deleting error screenshots with everything else.

This adapter wraps three framework surfaces:

* ``TaskExecutor.error_screenshot_name`` - remembers which task class and
  exception class produced the upcoming screenshot name.
* ``Screenshot.add_task`` - saves error screenshots synchronously inside the
  ``communicate.screenshot`` callback instead of queueing them to the worker
  thread (through ``generate_screen_shot`` so privacy masking and box drawing
  still apply), then writes the path to ``ok-script.log``,
  ``logs/ok-spa-diagnostics.jsonl`` and ``logs/ok-spa-events.jsonl``.
* ``Screenshot._cleanup_folders`` - clears / ages the other screenshots as
  before but never deletes ``<screenshots>/error``; that folder is pruned to
  its newest ``ERROR_SCREENSHOT_KEEP`` files instead.

Error screenshots are exported first by :mod:`src.log_export`.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from collections import OrderedDict

from ok import Logger
from ok.core.screenshot import Screenshot, get_folder_size, remove_old_files, screenshot_file_stem
from ok.util.file import clear_folder

from src.diagnostic_log import record_diagnostic
from src.error_artifacts import ERROR_SCREENSHOT_SUBDIR
from src.event_log import record_event

logger = Logger.get_logger(__name__)

# Enough history for weeks of occasional failures; older files are pruned so a
# repeating failure cannot fill the disk.  Export only takes the newest few.
ERROR_SCREENSHOT_KEEP = 40
_CLEANUP_LIMIT = 300 * 1024 * 1024
_CLEANUP_AGE_DAYS = 7
_ERROR_CONTEXT_LIMIT = 32

_context_lock = threading.Lock()
_error_contexts: "OrderedDict[str, tuple[str, str]]" = OrderedDict()


def _context_key(name):
    return str(name or "").replace("\\", "/").rsplit("/", 1)[-1]


def _remember_error_context(name, task_name, error_name):
    key = _context_key(name)
    if not key:
        return
    with _context_lock:
        _error_contexts[key] = (task_name, error_name)
        _error_contexts.move_to_end(key)
        while len(_error_contexts) > _ERROR_CONTEXT_LIMIT:
            _error_contexts.popitem(last=False)


def _forget_error_contexts():
    """Drop remembered task/error names (used by tests)."""
    with _context_lock:
        _error_contexts.clear()


def _error_context(name):
    with _context_lock:
        return _error_contexts.get(_context_key(name))


def _is_error_folder(screenshot, folder):
    root = getattr(screenshot, "screenshot_folder", None)
    if not root or not folder:
        return False
    try:
        error_dir = os.path.join(os.fspath(root), ERROR_SCREENSHOT_SUBDIR)
        return os.path.normcase(os.path.abspath(os.fspath(folder))) == os.path.normcase(
            os.path.abspath(error_dir)
        )
    except (TypeError, ValueError):
        return False


def _display_path(path):
    """Workspace-relative path (matches the export layout) or the absolute path."""
    try:
        relative = os.path.relpath(path)
    except ValueError:
        return str(path)
    if relative.startswith("..") or os.path.isabs(relative):
        return str(path)
    return relative.replace("\\", "/")


def _boxed_path(original):
    suffix = "_original.png"
    if original.endswith(suffix):
        return original[: -len(suffix)] + "_boxed.png"
    return None


def _record_saved_error(saved, name):
    task_name, error_name = _error_context(name) or ("unknown", "")
    rel = _display_path(saved)
    boxed = _boxed_path(saved)
    rel_boxed = _display_path(boxed) if boxed and os.path.exists(boxed) else None
    try:
        detail = f"{task_name} error screenshot saved: {rel}"
        if rel_boxed:
            detail += f" (boxed: {rel_boxed})"
        logger.error(detail)
    except Exception:
        pass
    record_diagnostic(
        task_name,
        "error_screenshot",
        screenshot=rel,
        boxed=rel_boxed,
        error=error_name or None,
    )
    record_event(task_name, "error_screenshot", image=saved)


def _inside(path, folder):
    path = os.path.normcase(os.path.abspath(path))
    folder = os.path.normcase(os.path.abspath(folder))
    return path == folder or path.startswith(folder + os.sep)


def _clear_except(folder, keep_name):
    if not folder:
        return
    folder = os.fspath(folder)
    if not os.path.exists(folder):
        os.makedirs(folder, exist_ok=True)
        return
    if not os.path.isdir(folder):
        return
    keep = os.path.normcase(os.path.abspath(os.path.join(folder, keep_name)))
    for entry in os.scandir(folder):
        if os.path.normcase(os.path.abspath(entry.path)) == keep:
            continue
        try:
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path)
            else:
                os.remove(entry.path)
        except OSError as error:
            logger.debug(f"could not remove {entry.path}: {error}")


def _remove_old_except(folder, days, keep_name):
    if not folder:
        return
    folder = os.fspath(folder)
    if not os.path.exists(folder):
        logger.info("mkdirs {}".format(folder))
        os.makedirs(folder)
        return
    keep = os.path.join(folder, keep_name)
    cutoff = time.time() - days * 86400
    for dirpath, _dirnames, filenames in os.walk(folder):
        if _inside(dirpath, keep):
            continue
        for filename in filenames:
            fp = os.path.join(dirpath, filename)
            try:
                if os.path.getmtime(fp) < cutoff:
                    os.remove(fp)
            except OSError:
                pass


def _prune_error_screenshots(folder, keep=ERROR_SCREENSHOT_KEEP):
    if not folder or not os.path.isdir(folder):
        return
    folder = os.fspath(folder)
    files = []
    for entry in os.scandir(folder):
        try:
            if entry.is_file():
                files.append((entry.stat().st_mtime, entry.path))
        except OSError:
            continue
    # A unified failure diagnostic is an image plus its JSON sidecar.  Keep
    # and prune them as one failure so an export never inherits half a pair.
    names = {os.path.basename(path) for _mtime, path in files}
    groups = {}
    for mtime, path in files:
        name = os.path.basename(path)
        stem, suffix = os.path.splitext(name)
        suffix = suffix.lower()
        companion = None
        if suffix == ".json":
            companion = stem + ".png"
        elif suffix == ".png":
            companion = stem + ".json"
        key = ("pair", stem) if companion and companion in names else ("file", name)
        groups.setdefault(key, []).append((mtime, path))
    ordered = sorted(
        groups.values(),
        key=lambda group: max(item[0] for item in group),
        reverse=True,
    )
    for group in ordered[keep:]:
        for _mtime, path in group:
            try:
                os.remove(path)
            except OSError:
                pass


def _cleanup_preserving_error_screenshots(screenshot):
    click_folder = getattr(screenshot, "click_screenshot_folder", None)
    try:
        if get_folder_size(click_folder) > _CLEANUP_LIMIT:
            clear_folder(click_folder)
        else:
            remove_old_files(click_folder, _CLEANUP_AGE_DAYS)
    except OSError as error:
        logger.debug(f"cleanup of click screenshots failed: {error}")

    folder = getattr(screenshot, "screenshot_folder", None)
    if not folder:
        return
    try:
        too_big = get_folder_size(folder) > _CLEANUP_LIMIT
        wipe = (
            getattr(screenshot, "debug", False)
            and getattr(screenshot, "screenshot_folder_configured", False)
        ) or too_big
        if wipe:
            logger.info(f"clear {folder} (keeping {ERROR_SCREENSHOT_SUBDIR})")
            _clear_except(folder, ERROR_SCREENSHOT_SUBDIR)
        else:
            logger.info(f"remove_old_files {folder} (keeping {ERROR_SCREENSHOT_SUBDIR})")
            _remove_old_except(folder, _CLEANUP_AGE_DAYS, ERROR_SCREENSHOT_SUBDIR)
        _prune_error_screenshots(os.path.join(folder, ERROR_SCREENSHOT_SUBDIR))
    except OSError as error:
        logger.debug(f"cleanup of screenshots failed: {error}")


def install_error_screenshots(app=None, *, screenshot_cls=None, executor_cls=None):
    """Install the error-screenshot adapter; idempotent.

    ``app`` is accepted for symmetry with the other installers and is unused.
    ``screenshot_cls`` / ``executor_cls`` are injectable for tests.
    Returns False without wrapping anything when the installed ok-script
    Screenshot / TaskExecutor contract does not match the supported version.
    """
    from src.ui_patch_guard import (
        ERROR_SCREENSHOTS_REQUIREMENTS,
        ERROR_SCREENSHOTS_SIGNATURES,
        guard_ui_patch,
    )

    if not guard_ui_patch(
        "error screenshot preservation",
        ERROR_SCREENSHOTS_REQUIREMENTS,
        ERROR_SCREENSHOTS_SIGNATURES,
    ):
        return False
    if screenshot_cls is None:
        screenshot_cls = Screenshot
    if executor_cls is None:
        from ok.task.TaskExecutor import TaskExecutor

        executor_cls = TaskExecutor

    original_add_task = screenshot_cls.add_task
    if not getattr(original_add_task, "_ok_spa_error_screenshot_wrapped", False):

        def add_task_saving_errors(self, frame, folder, name=None, show_box=False, frame_box=None):
            if frame is not None and name and _is_error_folder(self, folder):
                # The unified failure diagnostic already wrote an annotated
                # picture (and its sidecar) before the exception reached the
                # executor.  Do not spend export slots on a second unmarked
                # original/boxed copy of the same failure.
                try:
                    from src.task_failure_diagnostics import has_recent_capture

                    task_name, _error_name = _error_context(name) or ("unknown", "")
                    if task_name != "unknown" and has_recent_capture(task_name):
                        return None
                except Exception:
                    pass
                saved = None
                try:
                    # generate_screen_shot keeps privacy masking, unique naming
                    # and the optional boxed copy; only the timing changes.
                    saved = self.generate_screen_shot(
                        frame,
                        self.ui_dict.copy(),
                        folder,
                        screenshot_file_stem(name),
                        show_box,
                        frame_box,
                    )
                except Exception:
                    logger.exception("saving the error screenshot failed; queueing it instead")
                if saved:
                    try:
                        _record_saved_error(saved, name)
                    except Exception:
                        logger.exception("recording the error screenshot failed")
                    return
            return original_add_task(self, frame, folder, name, show_box, frame_box)

        add_task_saving_errors._ok_spa_error_screenshot_wrapped = True
        screenshot_cls.add_task = add_task_saving_errors

    original_cleanup = screenshot_cls._cleanup_folders
    if not getattr(original_cleanup, "_ok_spa_error_screenshot_wrapped", False):

        def cleanup_preserving_errors(self):
            _cleanup_preserving_error_screenshots(self)

        cleanup_preserving_errors._ok_spa_error_screenshot_wrapped = True
        screenshot_cls._cleanup_folders = cleanup_preserving_errors

    module = sys.modules.get(getattr(executor_cls, "__module__", "") or "")
    original_name = getattr(module, "error_screenshot_name", None) if module is not None else None
    if callable(original_name) and not getattr(original_name, "_ok_spa_error_context_wrapped", False):

        def error_screenshot_name(task, error):
            name = original_name(task, error)
            try:
                _remember_error_context(name, type(task).__name__, type(error).__name__)
            except Exception:
                pass
            return name

        error_screenshot_name._ok_spa_error_context_wrapped = True
        module.error_screenshot_name = error_screenshot_name
    return True
