"""Lazily created logger shared by the child-session launcher and its hooks.

The helper redirects stdout/stderr to its own log file before logging, so the
ok-script logger must not be created at import time.  This module lives apart
from ``src.child_session_launch`` so the ok-script compatibility adapter can
import the logger without importing the launcher (which installs the adapter).
"""
from __future__ import annotations

import threading

_logger = None
_logger_lock = threading.Lock()


def _get_logger():
    """The ok-script logger, created lazily so the helper can redirect stdout first."""
    global _logger
    if _logger is None:
        with _logger_lock:
            if _logger is None:
                from ok.util.logger import Logger

                _logger = Logger.get_logger(__name__)
    return _logger
