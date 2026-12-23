"""Make pyappify understand ok-spa's appended-beta test version tags.

Stable tags are ``vX.Y`` / ``vX.Y.Z``; test builds lead up to that stable
version, keep its number and append ``betaN`` (``v0.15beta1``,
``v0.15beta2`` ...).  pyappify 1.0.30 cannot compare such suffixes, so the
update card would show test builds as "other"/older instead of recognising
both betas and their final stable release as updates.

This module rebinds pyappify's version comparison and ordering at startup.
Tags are ordered by numeric version, then by channel:

    v0.14 < v0.15beta1 < v0.15beta2 < v0.15 < v0.16beta1 < v0.16

Standard legacy tags (for example ``v0.1.4-beta.1``) still sort before their
base release, so upgrades from the old scheme work as well.  Whether a tag is
listed for ordinary users is still decided by the unchanged
``is_release_version`` / GitHub prerelease flag: appended betas are always
prereleases.

The same installer also lets the packaged (in-process) updater honour the
"check test versions" choice when MirrorChyan is the first update source.
pyappify 1.0.30 always asks MirrorChyan for its ``stable`` channel and ignores
``release_only=False``; the wrappers below ask the ``beta`` channel as well
when test builds are requested, and download a prerelease target from that
channel.  Git-setup launchers perform these queries outside this process.
"""
from __future__ import annotations

import contextvars
import re

from ok import Logger

from src.pyappify_contract import EXPECTED_PYAPPIFY_VERSION, update_versions_contract_issues

logger = Logger.get_logger(__name__)

_PLAIN_RE = re.compile(r"[vV]?(\d+\.\d+(?:\.\d+){0,2})")
_APPENDED_BETA_RE = re.compile(r"[vV]?(\d+\.\d+(?:\.\d+){0,2})beta(\d+)")


def _base_key(numbers: str) -> tuple[int, int, int, int]:
    parts = [int(part) for part in numbers.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def version_order_key(version):
    """Return a comparable key, or None when ``version`` is not a version tag."""
    if not isinstance(version, str):
        return None
    text = version.strip()
    match = _APPENDED_BETA_RE.fullmatch(text)
    if match:
        # Test builds precede the stable version they lead up to.
        return _base_key(match.group(1)) + (0, int(match.group(2)))
    match = _PLAIN_RE.fullmatch(text)
    if match:
        return _base_key(match.group(1)) + (1, 0)
    try:
        from pyappify.versions import version_tag_key
        standard = version_tag_key(text)
    except Exception:
        standard = None
    if standard is None:
        return None
    # Keep pyappify's ordering for legacy suffixes: dev/alpha/beta/rc < release < post.
    parts = tuple(standard[:4])
    stage = int(standard[4]) - 5
    number = standard[5]
    return parts + (stage, number if isinstance(number, int) and number >= 0 else 0)


def is_greater_version(version1, version2) -> bool:
    """True only when both values parse and ``version1`` sorts after ``version2``."""
    first = version_order_key(version1)
    second = version_order_key(version2)
    if first is None or second is None:
        return False
    return first > second


def sort_version_tags(tag_names):
    """Return version tags newest first under ``version_order_key``."""
    keyed = [(version_order_key(name), name) for name in tag_names]
    keyed = [(key, name) for key, name in keyed if key is not None]
    keyed.sort(key=lambda item: item[1])
    keyed.sort(key=lambda item: item[0], reverse=True)
    return [name for _key, name in keyed]


def mirrorchyan_channel(release_only: bool) -> str:
    """Return the MirrorChyan channel a version query should use.

    Ordinary checks only look at ``stable``; asking for test versions also
    needs the ``beta`` channel because MirrorChyan keeps one channel per
    query and never returns test builds from ``stable``.
    """
    return "stable" if release_only else "beta"


_beta_listing = contextvars.ContextVar("ok_spa_beta_listing", default=False)
_beta_target = contextvars.ContextVar("ok_spa_beta_target", default=False)

_original_package_version_list = None
_original_mirrorchyan_versions = None
_original_mirrorchyan_query = None
_original_package_plan = None


def _package_version_list_with_beta(number_versions=10, release_only=True, timeout=120, exit_event=None):
    token = _beta_listing.set(not release_only)
    try:
        return _original_package_version_list(
            number_versions, release_only, timeout=timeout, exit_event=exit_event
        )
    finally:
        _beta_listing.reset(token)


def _mirrorchyan_versions_with_beta(source, package, current, app_dir, timeout):
    notes = _original_mirrorchyan_versions(source, package, current, app_dir, timeout)
    if not _beta_listing.get() or not isinstance(source, dict) or source.get("type") != "mirrorchyan":
        return notes
    # pyappify's MirrorChyan listing returns only the latest build of one
    # channel.  Merge stable and beta so checking test versions does not hide
    # the ordinary stable release.
    beta_source = dict(source, channel=mirrorchyan_channel(False))
    for version, lines in _original_mirrorchyan_versions(beta_source, package, current, app_dir, timeout).items():
        notes.setdefault(version, lines)
    return notes


def _mirrorchyan_query_with_beta_target(source, package, current_version, cdk, timeout):
    if _beta_target.get() and isinstance(source, dict) and source.get("type") == "mirrorchyan":
        source = dict(source, channel=mirrorchyan_channel(False))
    return _original_mirrorchyan_query(source, package, current_version, cdk, timeout)


def _package_plan_with_beta_channel(app_dir, package, version, timeout):
    from pyappify import versions
    try:
        release = bool(versions.is_release_version(version))
    except Exception:
        release = True
    token = _beta_target.set(not release)
    try:
        return _original_package_plan(app_dir, package, version, timeout)
    finally:
        _beta_target.reset(token)


_installed = False


def install_update_versions() -> bool:
    """Patch pyappify's version helpers once; safe to call repeatedly.

    The replaced members are private to pyappify 1.0.30, so the contract is
    checked first; on any mismatch pyappify is left untouched and False is
    returned.
    """
    global _installed, _original_package_version_list, _original_mirrorchyan_versions
    global _original_mirrorchyan_query, _original_package_plan
    if _installed:
        return True
    issues = update_versions_contract_issues()
    if issues:
        logger.error(
            f"version ordering adapter not installed: pyappify {EXPECTED_PYAPPIFY_VERSION} "
            f"contract mismatch: {'; '.join(issues)}"
        )
        return False
    try:
        import pyappify
        from pyappify import package_update, versions
    except Exception as e:
        logger.error(f'pyappify is unavailable, version ordering not installed: {e}')
        return False

    # ok-script's update card calls pyappify.is_greater_version; pyappify's own
    # package listing compares and sorts through its imported bindings.
    versions.is_greater_version = is_greater_version
    versions.sort_version_tags = sort_version_tags
    pyappify.is_greater_version = is_greater_version
    package_update.is_greater_version = is_greater_version
    package_update.sort_version_tags = sort_version_tags

    # The packaged updater's MirrorChyan source ignores release_only in
    # pyappify 1.0.30.  Keep its private helpers untouched on mismatch (the
    # contract above covers every member wrapped here).
    _original_package_version_list = package_update.get_version_list
    _original_mirrorchyan_versions = package_update._mirrorchyan_versions
    _original_mirrorchyan_query = package_update._mirrorchyan_query
    _original_package_plan = package_update._package_plan
    package_update.get_version_list = _package_version_list_with_beta
    package_update._mirrorchyan_versions = _mirrorchyan_versions_with_beta
    package_update._mirrorchyan_query = _mirrorchyan_query_with_beta_target
    package_update._package_plan = _package_plan_with_beta_channel
    _installed = True
    logger.info('installed appended-beta version ordering for application updates')
    return True
