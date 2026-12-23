"""Expose the packaged updater's MirrorChyan controls in a source checkout.

PyAppify intentionally hides its MirrorChyan settings when it is not running
from an installed package, while ok-spa's git checkout has its own updater.
Keep that safety boundary, but reuse the packaged CDK validation and
MirrorChyan release query so update bugs can be reproduced while developing.
Like the packaged updater, a saved CD-KEY selects MirrorChyan and otherwise
GitHub is used.  Source checkouts still update through Git.
"""
from __future__ import annotations

import os

from ok import Logger

from src.pyappify_contract import EXPECTED_PYAPPIFY_VERSION, dev_update_source_contract_issues
from src.update_versions import mirrorchyan_channel

logger = Logger.get_logger(__name__)

SOURCE_GITHUB = 'github'
SOURCE_MIRRORCHYAN = 'mirrorchyan'
CDK_ENV = 'PYAPPIFY_MIRRORCHYAN_CDK'

# A private file: the CDK is user input and must never be committed or logged.
STORAGE_NAME = 'dev_update_source'
KEY_SOURCE = 'source'
KEY_CDK = 'mirrorchyan_cdk'

_storage = None
_rid = ''
_installed = False
_github_version_list = None


def _settings():
    global _storage
    if _storage is None:
        from ok.util.config import Config
        _storage = Config(STORAGE_NAME, {KEY_SOURCE: '', KEY_CDK: ''})
    return _storage


def _cdk():
    try:
        saved = str(_settings().get(KEY_CDK) or '')
    except Exception as error:
        logger.debug(f'could not read the development MirrorChyan CDK: {error}')
        saved = ''
    return (os.environ.get(CDK_ENV) or saved).strip()


def _sources():
    return [SOURCE_GITHUB] + ([SOURCE_MIRRORCHYAN] if _rid else [])


def _selected_source():
    if SOURCE_MIRRORCHYAN in _sources() and _cdk():
        return SOURCE_MIRRORCHYAN
    return SOURCE_GITHUB


def get_update_sources():
    """Return the same shape as pyappify.get_update_sources()."""
    sources = _sources()
    return {
        'sources': sources,
        'selected': _selected_source(),
        'chosen': False,
        'has_mirrorchyan_cdk': bool(_cdk()),
        'mirrorchyan_rid': _rid if SOURCE_MIRRORCHYAN in sources else None,
    }


def set_update_source(source_type):
    """Validate the legacy source argument; the source is selected automatically."""
    value = str(source_type or '').strip().lower()
    if value and value not in _sources():
        raise ValueError(f'Update source {value!r} is not configured; choose from {_sources()}')
    return get_update_sources()


def set_mirrorchyan_cdk(cdk):
    """Store a validated CDK locally, or remove the saved value when empty."""
    if not isinstance(cdk, str):
        raise TypeError('cdk must be a string')
    _settings()[KEY_CDK] = cdk.strip()
    return get_update_sources()


def set_mirrorchyan_rid(rid):
    """Use the application's configured resource ID for the dev adapter."""
    global _rid
    if not isinstance(rid, str):
        raise TypeError('rid must be a string')
    _rid = rid.strip()
    return get_update_sources()


def check_mirrorchyan_cdk(cdk, rid=None, timeout=10):
    """Validate a CDK through the packaged updater's API, with its Windows source."""
    if not isinstance(cdk, str) or not cdk.strip():
        raise ValueError('cdk must be a non-empty string')
    resource = (rid or _rid).strip()
    if not resource:
        raise ValueError('MirrorChyan RID is not configured')
    import pyappify
    from pyappify import package_update

    # pyappify.check_mirrorchyan_cdk(rid=...) builds a source without an OS.
    # MirrorChyan answers that probe with 8001 "resource not found" unless the
    # Windows platform is present, so use the same full query coordinates as
    # the packaged app's updater instead of exposing a misleading error.
    source = {'type': SOURCE_MIRRORCHYAN, 'rid': resource, 'os': 'win'}
    current = getattr(pyappify, 'app_version', None) or ''
    try:
        data = package_update._mirrorchyan_query(source, {}, current, cdk.strip(), timeout)
    except package_update.MirrorChyanError as error:
        if error.code in package_update.MIRRORCHYAN_CDK_ERRORS:
            return {
                'valid': False,
                'code': error.code,
                'message': package_update.MIRRORCHYAN_ERRORS.get(error.code, str(error)),
                'expires_at': None,
            }
        raise
    expires = data.get('cdk_expired_time')
    return {
        'valid': True,
        'code': 0,
        'message': '',
        'expires_at': int(expires) if isinstance(expires, (int, float)) and expires else None,
    }


def _mirrorchyan_version_list(number_versions=10, timeout=120, exit_event=None, release_only=True):
    import pyappify
    from pyappify import package_update

    if exit_event is not None:
        package_update._process._raise_if_exit_requested(exit_event)
    current = getattr(pyappify, 'app_version', None)
    # Match pyappify.yml: the in-app package is the Windows build without an
    # architecture lock.  Never pass the CDK here: version queries need none,
    # and a CDK query would reserve a download from the user's daily quota.
    # MirrorChyan answers one channel per query: the stable channel never
    # reports test builds.  Asking for test versions merges both channels so
    # the ordinary stable release stays visible too.
    channels = (mirrorchyan_channel(True),) if release_only else (mirrorchyan_channel(True), mirrorchyan_channel(False))
    notes = {}
    for channel in channels:
        source = {'type': SOURCE_MIRRORCHYAN, 'rid': _rid, 'os': 'win'}
        if channel != mirrorchyan_channel(True):
            source['channel'] = channel
        data = package_update._mirrorchyan_query(source, {}, current or '', '', timeout)
        notes[str(data['version_name'])] = package_update._note_lines(data.get('release_note'))
    if current and current not in notes:
        notes[current] = []
    return package_update._entries(notes, current, number_versions)


def _dev_get_version_list(number_versions=10, release_only=True, timeout=120, exit_event=None):
    if _selected_source() == SOURCE_MIRRORCHYAN:
        try:
            return _mirrorchyan_version_list(number_versions, timeout, exit_event, release_only)
        except Exception as error:
            # Like the packaged updater, keep the next configured source as a
            # fallback.  The exception text never contains the CDK: this query
            # did not send it.
            logger.warning(f'MirrorChyan version query failed in development; '
                           f'falling back to the Git checkout list: {error}')
    return _github_version_list(
        number_versions=number_versions, release_only=release_only,
        timeout=timeout, exit_event=exit_event,
    )


def _setup_mirrorchyan_for_checkout(config, pyappify_module):
    """Bypass only PyAppify's package-install gate for the development UI."""
    import pyappify
    from ok.ui.qt.about import MirrorChyan as mirror_ui

    if pyappify_module is not pyappify:
        return _original_setup_mirrorchyan(config, pyappify_module)
    if mirror_ui.is_pyappify_disabled() or pyappify_module is None:
        return None
    missing = [name for name in mirror_ui._REQUIRED_API
               if not callable(getattr(pyappify_module, name, None))]
    if missing:
        if mirror_ui.mirrorchyan_rid(config):
            logger.warning(f'mirrorchyan_rid is set but pyappify lacks {missing}')
        return None
    try:
        if pyappify_module.is_package_install():
            return _original_setup_mirrorchyan(config, pyappify_module)
        info = pyappify_module.set_mirrorchyan_rid(mirror_ui.mirrorchyan_rid(config))
    except Exception as error:
        logger.error(f'reading the development update sources failed: {error}', error)
        return None
    if not isinstance(info, dict) or mirror_ui.MIRRORCHYAN not in (info.get('sources') or []):
        return None
    return info


_original_setup_mirrorchyan = None


def install_dev_update_source(rid=''):
    """Enable the MirrorChyan update controls only for an unpackaged checkout.

    Returns True when the development adapter is active.  Safe to call again
    with a refreshed RID; never patches an installed/portable package.  The
    pyappify 1.0.30 / ok-script UI members it replaces are checked first: on
    any mismatch nothing is patched, an error is logged and False is returned.
    """
    global _installed, _rid, _github_version_list, _original_setup_mirrorchyan
    try:
        import pyappify
    except Exception as error:
        logger.debug(f'pyappify unavailable; development update source not installed: {error}')
        return False
    try:
        if pyappify.is_package_install():
            return False
    except Exception as error:
        logger.debug(f'could not determine the PyAppify install type: {error}')
        return False
    if _installed:
        if rid:
            _rid = str(rid).strip()
        return True
    issues = dev_update_source_contract_issues()
    if issues:
        logger.error(
            f"development update source adapter not installed: pyappify {EXPECTED_PYAPPIFY_VERSION} "
            f"contract mismatch: {'; '.join(issues)}"
        )
        return False
    if rid:
        _rid = str(rid).strip()
    try:
        from ok.ui.qt.about import AboutTab as about_tab_ui
        from ok.ui.qt.about import MirrorChyan as mirror_ui
    except Exception as error:
        logger.debug(f'PySide6 update UI unavailable; development update source not installed: {error}')
        return False

    _github_version_list = pyappify.get_version_list
    pyappify.get_update_sources = get_update_sources
    pyappify.set_update_source = set_update_source
    pyappify.set_mirrorchyan_cdk = set_mirrorchyan_cdk
    pyappify.set_mirrorchyan_rid = set_mirrorchyan_rid
    pyappify.check_mirrorchyan_cdk = check_mirrorchyan_cdk
    pyappify.get_version_list = _dev_get_version_list
    _original_setup_mirrorchyan = mirror_ui.setup_mirrorchyan
    mirror_ui.setup_mirrorchyan = _setup_mirrorchyan_for_checkout
    about_tab_ui.setup_mirrorchyan = _setup_mirrorchyan_for_checkout
    _installed = True
    logger.info('installed MirrorChyan update source controls for the development checkout')
    return True
