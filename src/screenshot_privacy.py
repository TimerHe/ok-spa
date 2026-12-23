"""Privacy blackout for saved screenshots and outgoing notification images.

The live capture frame is never modified: recognition keeps working on the raw
pixels.  Only copies written by ok-script's Screenshot service (auto saves,
click screenshots, the UI capture button, MCP observations) and copies handed
to notification providers have their UID area painted solid black.  Template
capture is intentionally left untouched because masking there would corrupt
the stored matching asset; the settings help text tells users not to share
unmasked template captures.

The fixed UID rectangle is relative to the 16:9 game viewport, not to a window
that may contain black bars or borders.  A frame is masked by ratio only when
it is a confirmed 16:9 client view without dark edge bands (or ok-script's
known title-bar capture whose client area passes the same checks).  Every
other shape gets an opaque placeholder of the same size, so a shifted UID can
never slip outside the black box.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

from src.config_options import MASK_ENABLED_KEY, privacy_mask_option
from src.frame_geometry import (
    ASPECT_RATIO,
    ASPECT_TOLERANCE,
    CAPTURE_WITH_TITLE_BAR,
    CLIENT_BOTTOM,
    CLIENT_LEFT,
    CLIENT_RIGHT,
    CLIENT_TOP,
)
from src.screenshot_diagnostic import mask_private, parse_region

# A dark band along an outer edge can shift the UID box.  Two pixels is below
# the width of the blackout box's own margin on a normal 1080p frame, so only
# a solid band at least that deep (and scaled up for larger frames) is treated
# as a possible bar rather than one dark artwork row.
_DARK_BAND_MAX_VALUE = 24
_DARK_BAND_MIN_PIXELS = 2
_DARK_BAND_HEIGHT_FRACTION = 0.002
_PLACEHOLDER_VALUE = 24

# Defaults used only when the saved settings are unavailable/corrupt: keep the
# mask on so a configuration error does not silently publish private pixels.
_FALLBACK_CONFIG = {
    MASK_ENABLED_KEY: True,
}

_installed_global_config = None


def privacy_regions(config=None):
    """Return the UID blackout region unless privacy masking is disabled."""
    # Only an explicit boolean False disables masking; missing or corrupt
    # values fail closed so a settings error cannot publish the UID.
    if config is not None and config.get(MASK_ENABLED_KEY, True) is False:
        return ()
    return (parse_region('uid'),)


def _dark_edge_band(pixels, minimum):
    """Return True when the outermost rows/columns form a solid dark band."""
    seen = 0
    for row in pixels:
        if row.size == 0:
            break
        try:
            peak = float(np.max(row))
        except (TypeError, ValueError):
            break
        if not np.isfinite(peak) or peak > _DARK_BAND_MAX_VALUE:
            break
        seen += 1
        if seen >= minimum:
            return True
    return False


def _has_unverified_edge_bands(view):
    """Detect black bars that could move the UID outside the fixed rectangle."""
    height, width = view.shape[:2]
    # RGBA pixels carry a synthetic alpha in masked frames; RGB decides darkness.
    rgb = view[..., :3] if view.ndim == 3 else view
    rows = min(height, max(
        _DARK_BAND_MIN_PIXELS,
        round(height * _DARK_BAND_HEIGHT_FRACTION),
    ))
    columns = min(width, max(
        _DARK_BAND_MIN_PIXELS,
        round(width * _DARK_BAND_HEIGHT_FRACTION),
    ))
    # swapaxes (not .T) keeps the channel axis last for RGB arrays.
    column_lines = rgb.swapaxes(0, 1)
    return (
        _dark_edge_band(rgb, rows)
        or _dark_edge_band(rgb[::-1], rows)
        or _dark_edge_band(column_lines, columns)
        or _dark_edge_band(column_lines[::-1], columns)
    )


def _confirmed_client_view(array):
    """Return ``(view, offset_x, offset_y)`` for a verified 16:9 client view.

    ``None`` means the UID's position relative to the frame cannot be confirmed.
    The known title-bar capture is checked on its 1920x1080 client area only;
    every other frame must itself be 16:9 within the project tolerance.
    """
    shape = getattr(array, 'shape', None)
    if shape is None or len(shape) not in (2, 3):
        return None
    if len(shape) == 3 and shape[2] not in (3, 4):
        return None
    height, width = shape[:2]
    if height <= 0 or width <= 0:
        return None
    if (height, width) == CAPTURE_WITH_TITLE_BAR:
        view = array[CLIENT_TOP:CLIENT_BOTTOM, CLIENT_LEFT:CLIENT_RIGHT]
        offset_x, offset_y = CLIENT_LEFT, CLIENT_TOP
    else:
        view = array
        offset_x, offset_y = 0, 0
    view_height, view_width = view.shape[:2]
    if view_height <= 0 or view_width <= 0:
        return None
    if abs(view_width / view_height - ASPECT_RATIO) > ASPECT_TOLERANCE:
        return None
    if _has_unverified_edge_bands(view):
        return None
    return view, offset_x, offset_y


def _placeholder_image(image):
    """Return a blank copy that shares only the input's size and mode family."""
    if image.mode == 'RGBA':
        return Image.new('RGBA', image.size, (_PLACEHOLDER_VALUE,) * 3 + (255,))
    return Image.new('RGB', image.size, (_PLACEHOLDER_VALUE,) * 3)


def _placeholder_array(array):
    placeholder = np.zeros_like(array)
    if placeholder.dtype == np.uint8:
        placeholder[...] = _PLACEHOLDER_VALUE
        if placeholder.ndim == 3 and placeholder.shape[2] == 4:
            placeholder[..., 3] = 255
    return placeholder


def mask_frame(image, config=None):
    """Return a masked copy of a BGR/RGB ndarray or PIL image; never mutate input.

    With privacy disabled the original object is returned as-is, which is safe
    because callers never modify it in place.

    With privacy enabled the fixed UID rectangle is used only for a verified
    16:9 view without dark edge bands.  Ambiguous, non-16:9, underlined and
    invalid frames become an opaque placeholder of the same size instead of
    risking an unmasked UID.
    """
    if image is None:
        return None
    regions = privacy_regions(config)
    if not regions:
        return image
    if isinstance(image, Image.Image):
        if image.mode in ('RGB', 'RGBA'):
            array = np.asarray(image)
        else:
            # Palette/grayscale modes cannot be safely reconstructed from indexed
            # pixels; convert to a real colour array before masking.
            array = np.asarray(image.convert('RGB'))
        layout = _confirmed_client_view(array)
        if layout is None:
            return _placeholder_image(image if image.mode in ('RGB', 'RGBA') else image.convert('RGB'))
        view, offset_x, offset_y = layout
        if offset_x == 0 and offset_y == 0:
            return Image.fromarray(mask_private(array, regions))
        out = np.array(array, copy=True)
        masked = mask_private(view, regions)
        out[
            offset_y:offset_y + masked.shape[0],
            offset_x:offset_x + masked.shape[1],
        ] = masked
        return Image.fromarray(out)
    layout = _confirmed_client_view(image)
    if layout is None:
        return _placeholder_array(image)
    view, offset_x, offset_y = layout
    if offset_x == 0 and offset_y == 0:
        return mask_private(image, regions)
    out = np.array(image, copy=True)
    masked = mask_private(view, regions)
    out[
        offset_y:offset_y + masked.shape[0],
        offset_x:offset_x + masked.shape[1],
    ] = masked
    return out


def _installed_config():
    global_config = _installed_global_config
    if global_config is None:
        return _FALLBACK_CONFIG
    try:
        return global_config.get_config(privacy_mask_option)
    except Exception:
        return _FALLBACK_CONFIG


def install_screenshot_privacy(app, *, screenshot_cls=None, notification_cls=None):
    """Install default-on privacy masking after OK() has created its services.

    The wrappers read the live settings on every call, so toggling the global
    option takes effect for subsequent saves without restarting the activity.
    ``screenshot_cls`` / ``notification_cls`` are injectable for tests.
    Returns False without wrapping anything when the installed ok-script
    Screenshot / NotificationManager contract does not match the supported
    version.
    """
    from src.ui_patch_guard import (
        SCREENSHOT_PRIVACY_REQUIREMENTS,
        SCREENSHOT_PRIVACY_SIGNATURES,
        guard_ui_patch,
    )

    if not guard_ui_patch(
        "screenshot privacy masking",
        SCREENSHOT_PRIVACY_REQUIREMENTS,
        SCREENSHOT_PRIVACY_SIGNATURES,
    ):
        return False
    global _installed_global_config
    _installed_global_config = getattr(app, 'global_config', None)
    if screenshot_cls is None:
        from ok.core.screenshot import Screenshot
        screenshot_cls = Screenshot
    if notification_cls is None:
        from ok.notification.manager import NotificationManager
        notification_cls = NotificationManager

    original_to_pil = screenshot_cls.to_pil_image
    if not getattr(original_to_pil, '_ok_spa_privacy_wrapped', False):
        def to_pil_image_masked(self, frame, processor=None):
            image = original_to_pil(self, frame, processor)
            return mask_frame(image, _installed_config())

        to_pil_image_masked._ok_spa_privacy_wrapped = True
        screenshot_cls.to_pil_image = to_pil_image_masked

    original_send = notification_cls._send
    if not getattr(original_send, '_ok_spa_privacy_wrapped', False):
        def _send_masked(self, title, message, images):
            if images:
                config = _installed_config()
                if isinstance(images, (list, tuple)):
                    images = [mask_frame(frame, config) for frame in images]
                else:
                    images = mask_frame(images, config)
            return original_send(self, title, message, images)

        _send_masked._ok_spa_privacy_wrapped = True
        notification_cls._send = _send_masked
    return True
