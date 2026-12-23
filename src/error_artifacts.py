"""Shared names for the error-screenshot artifacts.

Kept in a dependency-free module so both the screenshot plugin
(``src.error_screenshots``) and the failure diagnostics can agree on the
folder name without importing each other.
"""
from __future__ import annotations

ERROR_SCREENSHOT_SUBDIR = "error"
