"""Contract guards for the pyappify 1.0.30 internals replaced by ok-spa.

ok-script's updater is built on pyappify.  ok-spa replaces a few pyappify
members that have no public extension point in 1.0.30:

* ``src/update_mirror.py`` routes GitHub traffic through a custom mirror and
  chooses MirrorChyan only when a CD-KEY is saved;
* ``src/update_versions.py`` understands ok-spa's appended-beta version tags;
* ``src/dev_update_source.py`` exposes the MirrorChyan controls in a source
  checkout.

Each installer first calls the matching ``*_contract_issues()`` check.  When
the installed pyappify version, a replaced member, a consumed helper or its
signature differs, the installer logs the mismatch and leaves pyappify
untouched (returns ``False``).  The rationale and removal conditions are
documented in ``docs/development.md`` under "打包、更新与发布".
"""
from __future__ import annotations

import importlib
import importlib.metadata
import inspect

EXPECTED_PYAPPIFY_VERSION = "1.0.30"

MIRROR_CONTRACT: dict = {
    "signatures": {
        "pyappify.package_update._open": "(url, timeout, headers=None)",
        "pyappify.package_update._ordered_sources": "(app_dir, sources)",
        "pyappify.package_update._cdk": "(app_dir)",
        "pyappify.package_range.RemoteFile._open": "(self, start, end)",
    },
    "attributes": (),
    "constants": {
        "pyappify.package_update.SOURCE_GITHUB": "github",
        "pyappify.package_update.SOURCE_MIRRORCHYAN": "mirrorchyan",
        "pyappify.package_update.SOURCE_HTTP": "http",
    },
}

VERSIONS_CONTRACT: dict = {
    "signatures": {
        "pyappify.versions.is_greater_version": "(version1, version2)",
        "pyappify.versions.sort_version_tags": "(tag_names)",
        "pyappify.versions.version_tag_key": "(tag_name)",
        "pyappify.versions.is_release_version": "(tag_name)",
        "pyappify.package_update._relation": "(version, current)",
        "pyappify.package_update._entries": "(notes_by_version, current, number_versions)",
        "pyappify.package_update.get_version_list": "(number_versions=10, release_only=True, timeout=120, exit_event=None)",
        "pyappify.package_update._mirrorchyan_versions": "(source, package, current, app_dir, timeout)",
        "pyappify.package_update._mirrorchyan_query": "(source, package, current_version, cdk, timeout)",
        "pyappify.package_update._package_plan": "(app_dir, package, version, timeout)",
    },
    "attributes": (
        "pyappify.is_greater_version",
        "pyappify.package_update.is_greater_version",
        "pyappify.package_update.sort_version_tags",
    ),
    "constants": {},
}

_MIRRORCHYAN_ERRORS = {
    7001: "the MirrorChyan CDK has expired",
    7002: "the MirrorChyan CDK is invalid",
    7003: "the MirrorChyan CDK reached today's download limit",
    7004: "the MirrorChyan CDK is not for this app",
    7005: "the MirrorChyan CDK is blocked",
    8009: "a test CDK cannot download this package",
}

DEV_SOURCE_CONTRACT: dict = {
    "signatures": {
        "pyappify.get_update_sources": "()",
        "pyappify.set_update_source": "(source_type)",
        "pyappify.set_mirrorchyan_cdk": "(cdk)",
        "pyappify.set_mirrorchyan_rid": "(rid)",
        "pyappify.check_mirrorchyan_cdk": "(cdk, rid=None, timeout=10)",
        "pyappify.get_version_list": "(number_versions=10, release_only=True, timeout=120, exit_event=None)",
        "pyappify.is_package_install": "()",
        "pyappify.package_update._mirrorchyan_query": "(source, package, current_version, cdk, timeout)",
        "pyappify.package_update._note_lines": "(text)",
        "pyappify.package_update._entries": "(notes_by_version, current, number_versions)",
        "pyappify.package_update._process._raise_if_exit_requested": "(exit_event)",
        "ok.ui.qt.about.MirrorChyan.setup_mirrorchyan": "(config, pyappify_module)",
        "ok.ui.qt.about.MirrorChyan.mirrorchyan_rid": "(config)",
        "ok.ui.qt.about.MirrorChyan.is_pyappify_disabled": "()",
        "ok.ui.qt.about.MirrorChyan.should_choose_source": "(info)",
        "ok.ui.qt.about.AboutTab.AboutTab.__init__": "(self, config, pyappify_module=None, exit_event=None, parent=None)",
    },
    "attributes": (
        "ok.ui.qt.about.MirrorChyan.MirrorChyanCard",
        "ok.ui.qt.about.MirrorChyan._REQUIRED_API",
        "ok.ui.qt.about.MirrorChyan.MIRRORCHYAN",
        "ok.ui.qt.about.AboutTab.setup_mirrorchyan",
    ),
    "constants": {
        "pyappify.package_update.MIRRORCHYAN_API": "https://mirrorchyan.com/api/resources/{rid}/latest",
        "pyappify.package_update.MIRRORCHYAN_CDK_ERRORS": (7001, 7002, 7003, 7004, 7005, 8009),
        "pyappify.package_update.MIRRORCHYAN_ERRORS": _MIRRORCHYAN_ERRORS,
    },
}


def installed_pyappify_version() -> str | None:
    """Return the installed pyappify distribution version, or None."""
    try:
        return importlib.metadata.version("pyappify")
    except importlib.metadata.PackageNotFoundError:
        return None


def _resolve(path: str, resolver) -> object:
    """Resolve ``a.b.c`` by importing the longest importable module prefix."""
    parts = path.split(".")
    for split in range(len(parts) - 1, 0, -1):
        module_name = ".".join(parts[:split])
        try:
            target = resolver(module_name)
        except Exception:
            continue
        for attribute in parts[split:]:
            if not hasattr(target, attribute):
                raise LookupError(f"{path} is missing ({module_name} has no {attribute})")
            target = getattr(target, attribute)
        return target
    raise LookupError(f"{path} is missing (module {'.'.join(parts[:-1])} is unavailable)")


def pyappify_contract_issues(contract: dict, *, version: str | None = None, resolver=importlib.import_module) -> list[str]:
    """Return every mismatch between ``contract`` and the installed packages.

    A wrong pyappify version is reported alone: the member checks describe
    1.0.30 and would only add noise for another release.  ``resolver`` and
    ``version`` are injectable so the guard itself can be tested without
    touching the installed packages.
    """
    actual_version = installed_pyappify_version() if version is None else version
    if actual_version != EXPECTED_PYAPPIFY_VERSION:
        return [f"pyappify version is {actual_version!r}; expected {EXPECTED_PYAPPIFY_VERSION!r}"]

    issues: list[str] = []
    for path, expected in contract.get("signatures", {}).items():
        try:
            target = _resolve(path, resolver)
        except LookupError as error:
            issues.append(str(error))
            continue
        if not callable(target):
            issues.append(f"{path} is not callable")
            continue
        try:
            actual_signature = str(inspect.signature(target))
        except (TypeError, ValueError) as error:
            issues.append(f"{path} signature is unavailable: {error}")
            continue
        if actual_signature != expected:
            issues.append(f"{path} signature is {actual_signature}; expected {expected}")

    for path in contract.get("attributes", ()):
        try:
            _resolve(path, resolver)
        except LookupError as error:
            issues.append(str(error))

    for path, expected in contract.get("constants", {}).items():
        try:
            actual = _resolve(path, resolver)
        except LookupError as error:
            issues.append(str(error))
            continue
        if isinstance(expected, dict):
            if not isinstance(actual, dict):
                issues.append(f"{path} is {actual!r}; expected a mapping containing {expected!r}")
                continue
            for key, value in expected.items():
                if actual.get(key) != value:
                    issues.append(f"{path}[{key!r}] is {actual.get(key)!r}; expected {value!r}")
        elif actual != expected:
            issues.append(f"{path} is {actual!r}; expected {expected!r}")
    return issues


def update_mirror_contract_issues() -> list[str]:
    """Mismatches that block ``install_update_mirror()``."""
    return pyappify_contract_issues(MIRROR_CONTRACT)


def update_versions_contract_issues() -> list[str]:
    """Mismatches that block ``install_update_versions()``."""
    return pyappify_contract_issues(VERSIONS_CONTRACT)


def dev_update_source_contract_issues() -> list[str]:
    """Mismatches that block ``install_dev_update_source()``."""
    return pyappify_contract_issues(DEV_SOURCE_CONTRACT)
