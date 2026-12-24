"""Visual helpers for the combat-assist trigger task.

The old red-blob detector fired on decorative red pixels in the HUD.  The real
lock indicator is a small bright-white reticle, so the primary signal here is a
bright-pixel shape match against a reticle cropped from a real 2304x1440 frame.
The pending-dot detector remains available for offline analysis; Auto Battle
gates its hold on the fixed simplified-combat HUD and locks once per session.
The HUD and existing-lock checks have brightness-independent fallbacks so dark
scenes do not stop the task or cause it to toggle an existing lock off.
"""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


_CANVAS_WIDTH = 2304
_BATTLE_ASSETS = Path(__file__).resolve().parent.parent / "assets" / "battle"
_PROFILE_16X10 = "16x10"
_PROFILE_16X9 = "16x9"
_SIXTEEN_BY_NINE_TOLERANCE = 0.03
# 16:9 screenshots are matched with banks exported from native 1920x1080
# captures, normalised to 2304x1296.  The original templates stay as an
# independent legacy 16:10 profile: stretching those old captures is not a
# substitute for 16:9 calibration.
_VISION_TEMPLATE_PATHS = {
    _PROFILE_16X10: {
        "locked": (_BATTLE_ASSETS / "locked_reticle_2304x1440.png",),
        "pending": (_BATTLE_ASSETS / "pending_target_2304x1440.png",),
        "resolve": (_BATTLE_ASSETS / "resolve_prompt_2304x1440.png",),
        "dodge": (_BATTLE_ASSETS / "dodge_prompt_2304x1440.png",),
    },
    _PROFILE_16X9: {
        "locked": (
            _BATTLE_ASSETS / "locked_11_2304x1296.png",
            _BATTLE_ASSETS / "locked_12_2304x1296.png",
        ),
        "pending": (
            _BATTLE_ASSETS / "pending_target_7_2304x1296.png",
            _BATTLE_ASSETS / "pending_target_10_2304x1296.png",
        ),
        "resolve": (
            _BATTLE_ASSETS / "resolve_7_2304x1296.png",
            _BATTLE_ASSETS / "resolve_10_2304x1296.png",
            _BATTLE_ASSETS / "resolve_11_2304x1296.png",
            _BATTLE_ASSETS / "resolve_12_2304x1296.png",
        ),
        "dodge": (
            _BATTLE_ASSETS / "dodge_8_2304x1296.png",
            _BATTLE_ASSETS / "dodge_9_2304x1296.png",
        ),
    },
}
# Fixed HUD anchors used only to prove that the game is actually showing its
# simplified-combat interface.  The right-hand legend is static across the
# real combat captures; the left part of the bottom player status strip is
# static while its numeric HP value changes.  The UID/ping line is deliberately
# excluded: it is also visible in exploration and story screens.
_COMBAT_HUD_ANCHORS = {
    _PROFILE_16X9: (
        ("legend", _BATTLE_ASSETS / "hud_16x9_legend_2304x1296.png", 2088, 581),
        ("status", _BATTLE_ASSETS / "hud_16x9_status_2304x1296.png", 948, 1164),
    ),
    _PROFILE_16X10: (
        ("legend", _BATTLE_ASSETS / "hud_16x10_legend_2304x1440.png", 2090, 775),
    ),
}
# Some simplified-combat layouts move or occlude HUD regions independently.  A
# real capture pushes the right-hand legend 73 canvas pixels outwards, leaving
# its last few columns outside the frame.  Full-template matching cannot start
# that far to the right because OpenCV requires the entire template to fit.
# The first 120 columns still contain the text that makes the legend
# distinctive, and leave room for the search margin.  Another real Boss
# capture keeps the legend in its primary position while combat effects
# repaint the lower part of the player strip, so only its fixed bright core can
# be matched.  A live capture after a guard also shows a compact legend while
# no resolve prompt is on screen: its top rows move down by 50 canvas pixels
# and the resolve row disappears, while the bottom dodge row stays at y=731.
# Matching only that bottom row keeps the legend anchor usable between prompts.
# Entries here are alternative observations for the same named anchor, not a
# second all-or-nothing layout.  Every required anchor must still pass, using
# its strongest compatible observation.
_COMBAT_HUD_FALLBACK_ANCHORS = {
    _PROFILE_16X9: (
        ("legend", _BATTLE_ASSETS / "hud_16x9_legend_2304x1296.png", 2161, 581, 0, 204, 120),
        ("legend", _BATTLE_ASSETS / "hud_16x9_legend_2304x1296.png", 2088, 731, 150, 204, None),
        ("legend", _BATTLE_ASSETS / "hud_16x9_legend_2304x1296.png", 2161, 731, 150, 204, 120),
        ("status", _BATTLE_ASSETS / "hud_16x9_status_2304x1296.png", 948, 1208, 44, 56, None),
    ),
}
_HUD_CONTRAST_SIGMA = 2.0
_HUD_SEARCH_MARGIN = 12
# Two independent anchors must both match.  Keeping the threshold well above
# the scores of unrelated screens lets a faded (rather than absent) combat HUD
# remain usable during dark scenes and combat effects.
_DEFAULT_HUD_THRESHOLD = 0.55
# Very dark scenes often contain a gamma-compressed copy of the HUD: shapes are
# still there, but their bright-to-dark detail is concentrated in a few low
# pixel values.  Lift those values before retrying, rather than lowering the
# threshold until unrelated bright UI can pass.  A correlation peak is
# normalised for contrast, so this is especially useful for gamma-darkened
# capture pipelines and tone-mapped games.
_HUD_NIGHT_GAMMA = 0.55
_HUD_NIGHT_RETRY_FLOOR = 0.20
_LOCK_SHAPE_SIGMA = 2.0
_LOCK_SHAPE_MARGIN = 8
_LOCK_SHAPE_THRESHOLD = 0.60
_TEMPLATE_WHITE_LEVEL = 230
_FRAME_WHITE_LEVEL = 210
_FRAME_WHITE_LEVEL_16X9 = 225
_LOCK_PURE_WHITE_LEVEL = 240
_DEFAULT_LOCK_THRESHOLD = 0.72
_DEFAULT_PENDING_THRESHOLD = 0.60
_PENDING_CONTRAST_SIGMA = 2.0
# Bounds measured on real 2304x1440 frames.  The pending dot is a tiny neutral
# spot of light: about 8-15 px across, much brighter than the ring around it,
# and with almost no hue of its own.  A coloured HUD glyph can correlate with
# the high-pass silhouette, which is why correlation alone is not enough.
_PENDING_SEARCH_REGION = (0.06, 0.06, 0.94, 0.86)
_PENDING_CORE_RADIUS = 16
_PENDING_CORE_SAMPLE_RADIUS = 3
_PENDING_MIN_PEAK = 150.0
_PENDING_MIN_CONTRAST = 110.0
_PENDING_MAX_CHROMA = 14.0
_PENDING_MIN_AREA = 28
_PENDING_MAX_AREA = 120
_PENDING_MAX_EXTENT = 16
_PENDING_MIN_FILL = 0.46
_PENDING_MAX_ATTEMPTS = 256
_PENDING_HALF_BRIGHT = 0.5
_PENDING_CHROMA_PERCENTILE = 60
_DEFAULT_PROMPT_THRESHOLD = 0.60
# The combat keycap icons sit around (0.50, 0.70) on the 2304x1440 client.
# Keep the default search band tight: a dialog's decorative emblem at roughly
# (0.32, 0.45) can otherwise score as a resolve/dodge icon and cause stray
# right-clicks / Shift presses outside combat.
DEFAULT_PROMPT_REGION = (0.42, 0.62, 0.58, 0.76)
_DEFAULT_PROMPT_REGION = DEFAULT_PROMPT_REGION
# Region written by earlier releases.  Existing task configs still contain
# these values, so callers migrate that exact legacy tuple before searching.
LEGACY_PROMPT_REGION = (0.2, 0.25, 0.8, 0.8)
_PROMPT_REGION_KEYS = ("Left", "Top", "Right", "Bottom")
# Prompt icons are small and arrive through WGC scaling or compressed video.
# A light pre-blur followed by a wider high-pass keeps their silhouette
# distinctive while suppressing codec/sharpening noise that depressed the
# normalised score below the default threshold on real recordings.
_PROMPT_CONTRAST_SIGMA = 1.5
_PROMPT_PREBLUR_SIGMA = 0.5
# Both Gaussian kernels reach at most 6 px into the search rectangle.  A wider
# margin therefore gives the same pixels as filtering the whole canvas.
_PROMPT_FILTER_MARGIN = 12
# TM_CCOEFF_NORMED is scale-invariant: a prompt icon that is only a faint ghost
# (a few percent opacity during a black fade transition) still scores ~1.0
# against the template.  Real prompts keep most of the template's local
# contrast (measured 0.65-1.15 on captures, downscale and compressed video),
# while the fade ghost measured ~0.04.  Require a minimum contrast ratio so a
# near-black transition frame cannot trigger a click.
_PROMPT_MIN_CONTRAST_RATIO = 0.35


def _vision_profile(array):
    """Select calibrated template pixels from the frame's aspect ratio."""
    height, width = array.shape[:2]
    if height <= 0 or width <= 0:
        return _PROFILE_16X10
    aspect = float(width) / float(height)
    if abs(aspect - (16.0 / 9.0)) <= _SIXTEEN_BY_NINE_TOLERANCE:
        return _PROFILE_16X9
    return _PROFILE_16X10


def _template_paths(profile, kind):
    try:
        return _VISION_TEMPLATE_PATHS[profile][kind]
    except KeyError as exc:
        raise ValueError(f"unknown prompt kind: {kind}") from exc


@dataclass(frozen=True)
class TargetMarker:
    x: int
    y: int
    width: int
    height: int
    confidence: float
    area: float
    frame_width: int
    frame_height: int

    @property
    def center_x(self) -> float:
        return (self.x + self.width / 2) / self.frame_width

    @property
    def center_y(self) -> float:
        return (self.y + self.height / 2) / self.frame_height

    @property
    def distance_to_center(self) -> float:
        dx = self.center_x - 0.5
        dy = self.center_y - 0.5
        return dx * dx + dy * dy


@dataclass(frozen=True)
class PromptMatch:
    """A combat prompt icon found in the central search region."""

    x: int
    y: int
    width: int
    height: int
    confidence: float
    frame_width: int
    frame_height: int
    kind: str

    @property
    def center_x(self) -> float:
        return (self.x + self.width / 2) / self.frame_width

    @property
    def center_y(self) -> float:
        return (self.y + self.height / 2) / self.frame_height


@dataclass(frozen=True)
class CombatHudMatch:
    """Evidence that the simplified-combat HUD is visible in this frame."""

    confidence: float
    scores: tuple
    frame_width: int
    frame_height: int
    preprocess: str = "normal"


def _prepare_frame(frame):
    """Return a BGR frame normalized to the template's 2304px width."""
    if frame is None:
        return None
    array = np.asarray(frame)
    if array.ndim < 2 or array.shape[0] < 2 or array.shape[1] < 2:
        return None
    if array.dtype != np.uint8:
        array = np.clip(array, 0, 255).astype(np.uint8)
    if array.ndim == 2:
        bgr = cv2.cvtColor(array, cv2.COLOR_GRAY2BGR)
    elif array.shape[2] == 1:
        bgr = cv2.cvtColor(array[:, :, 0], cv2.COLOR_GRAY2BGR)
    elif array.shape[2] >= 3:
        bgr = np.ascontiguousarray(array[:, :, :3])
    else:
        return None
    height, width = bgr.shape[:2]
    if width != _CANVAS_WIDTH:
        target_height = max(1, int(round(height * _CANVAS_WIDTH / width)))
        bgr = cv2.resize(bgr, (_CANVAS_WIDTH, target_height), interpolation=cv2.INTER_CUBIC)
    return bgr


@lru_cache(maxsize=None)
def _locked_template_mask(path):
    template = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if template is None:
        raise FileNotFoundError(f"locked reticle template is missing: {path}")
    return (template.max(axis=2) > _TEMPLATE_WHITE_LEVEL).astype(np.float32)


@lru_cache(maxsize=None)
def _locked_shape_template(path):
    """Return the grayscale high-pass shape of a locked-reticle template."""
    template = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if template is None:
        raise FileNotFoundError(f"locked reticle template is missing: {path}")
    gray = template.astype(np.float32)
    return gray - cv2.GaussianBlur(gray, (0, 0), _LOCK_SHAPE_SIGMA)


@lru_cache(maxsize=None)
def _hud_anchor_template(path, rows=None, columns=None):
    """Return a cached high-pass template for one fixed HUD anchor."""
    patch = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if patch is None:
        raise FileNotFoundError(f"combat HUD anchor template is missing: {path}")
    gray = patch.astype(np.float32)
    contrast = gray - cv2.GaussianBlur(gray, (0, 0), _HUD_CONTRAST_SIGMA)
    if rows is not None:
        contrast = contrast[rows[0]:rows[1]]
    if columns is not None:
        contrast = contrast[:, :columns]
    return np.ascontiguousarray(contrast)


def _to_marker(location, marker_width, marker_height, confidence, area, original_size, canvas_size):
    original_width, original_height = original_size
    canvas_width, canvas_height = canvas_size
    scale_x = original_width / canvas_width
    scale_y = original_height / canvas_height
    x = int(round(location[0] * scale_x))
    y = int(round(location[1] * scale_y))
    width = max(1, int(round(marker_width * scale_x)))
    height = max(1, int(round(marker_height * scale_y)))
    return TargetMarker(x, y, width, height, confidence, area, original_width, original_height)


def _locate_locked_marker(canvas, original_size, profile, threshold):
    """Find the reticle in one normally contrasted BGR canvas."""
    white_level = _FRAME_WHITE_LEVEL_16X9 if profile == _PROFILE_16X9 else _FRAME_WHITE_LEVEL
    bright = (canvas.max(axis=2) > white_level).astype(np.float32)
    high_pass = None
    marker = None
    for path in _template_paths(profile, "locked"):
        template = _locked_template_mask(path)
        if template.shape[0] > bright.shape[0] or template.shape[1] > bright.shape[1]:
            continue
        hit = cv2.matchTemplate(bright, template, cv2.TM_CCORR)
        total = cv2.matchTemplate(bright, np.ones_like(template), cv2.TM_CCORR)
        recall = hit / float(template.sum())
        precision = hit / np.maximum(total, 1.0)
        score = 2.0 * recall * precision / np.maximum(recall + precision, 1e-6)
        _, best, _, location = cv2.minMaxLoc(score)
        best = float(best)
        if best < float(threshold):
            continue
        location_x, location_y = int(location[0]), int(location[1])
        patch = canvas[
            location_y:location_y + template.shape[0],
            location_x:location_x + template.shape[1],
        ]
        # Native 16:9 captures have a saturated white reticle core.  The
        # looser 210 threshold above finds its shape; requiring a genuinely
        # white pixel here rejects bright menu ornaments that merely have a
        # similar outline (the old 16:10 calibration is left unchanged).
        if profile == _PROFILE_16X9 and int(patch.max()) < _LOCK_PURE_WHITE_LEVEL:
            continue
        # Bright-pixel precision/recall alone can mistake a bright walk-by
        # object or an unrelated white HUD shape for the reticle.  Confirm the
        # same candidate with a grayscale high-pass correlation (the same
        # lighting-robust signal used by the pending-dot and prompt detectors).
        # Search only a small neighbourhood around the binary hit so a
        # different bright object elsewhere in the frame cannot satisfy it.
        if high_pass is None:
            gray = cv2.cvtColor(canvas, cv2.COLOR_BGR2GRAY).astype(np.float32)
            high_pass = gray - cv2.GaussianBlur(gray, (0, 0), _LOCK_SHAPE_SIGMA)
        shape = _locked_shape_template(path)
        shape_height, shape_width = shape.shape[:2]
        x0 = max(0, location_x - _LOCK_SHAPE_MARGIN)
        y0 = max(0, location_y - _LOCK_SHAPE_MARGIN)
        x1 = min(canvas.shape[1], location_x + template.shape[1] + _LOCK_SHAPE_MARGIN)
        y1 = min(canvas.shape[0], location_y + template.shape[0] + _LOCK_SHAPE_MARGIN)
        if x1 - x0 < shape_width or y1 - y0 < shape_height:
            continue
        response = cv2.matchTemplate(
            high_pass[y0:y1, x0:x1], shape, cv2.TM_CCOEFF_NORMED
        )
        _, shape_score, _, _ = cv2.minMaxLoc(response)
        if float(shape_score) < _LOCK_SHAPE_THRESHOLD:
            continue
        candidate = _to_marker(
            location, template.shape[1], template.shape[0], best, float(template.sum()),
            original_size, (canvas.shape[1], canvas.shape[0]),
        )
        if marker is None or candidate.confidence > marker.confidence:
            marker = candidate
    return marker


def find_locked_marker(frame, threshold=_DEFAULT_LOCK_THRESHOLD):
    """Return the locked-target reticle, or ``None`` when it is not visible.

    Matching is restricted to bright pixels so that arbitrary scenery cannot
    contribute to the score.  Precision and recall of the white mask are
    combined with their harmonic mean; the final score is in ``[0, 1]``.
    Night scenes can compress those pixels below the absolute white levels.
    If the ordinary pass finds nothing, retry once on a contrast-stretched
    copy so an existing lock is still recognized (and not toggled off by an
    automatic middle click).
    """
    array = np.asarray(frame) if frame is not None else None
    if array is None or array.ndim < 2:
        return None
    original_size = (int(array.shape[1]), int(array.shape[0]))
    if original_size[0] < 2 or original_size[1] < 2:
        return None
    canvas = _prepare_frame(frame)
    if canvas is None or canvas.shape[0] < 2 or canvas.shape[1] < 2:
        return None
    profile = _vision_profile(array)
    marker = _locate_locked_marker(canvas, original_size, profile, threshold)
    if marker is not None or int(array.max()) == int(array.min()):
        return marker
    # Stretch before resizing to the canvas width. Resampling afterwards would
    # soften the recovered reticle peak below the white-pixel gate.
    stretched = cv2.normalize(array, None, 0, 255, cv2.NORM_MINMAX)
    normalized_canvas = _prepare_frame(stretched)
    if normalized_canvas is None or np.array_equal(normalized_canvas, canvas):
        return None
    return _locate_locked_marker(normalized_canvas, original_size, profile, threshold)


def _combat_hud_anchor_scores(high_pass, anchors):
    """Score compatible HUD anchor observations near their calibrated positions."""
    canvas_height, canvas_width = high_pass.shape[:2]
    scores = []
    weakest = 1.0
    for anchor in anchors:
        name, path, expected_x, expected_y = anchor[:4]
        rows = anchor[4:6] or None
        columns = anchor[6] if len(anchor) > 6 else None
        template = _hud_anchor_template(path, rows, columns)
        template_height, template_width = template.shape[:2]
        x0 = max(0, expected_x - _HUD_SEARCH_MARGIN)
        y0 = max(0, expected_y - _HUD_SEARCH_MARGIN)
        x1 = min(canvas_width, expected_x + template_width + _HUD_SEARCH_MARGIN)
        y1 = min(canvas_height, expected_y + template_height + _HUD_SEARCH_MARGIN)
        if x1 - x0 < template_width or y1 - y0 < template_height:
            return None
        response = cv2.matchTemplate(
            high_pass[y0:y1, x0:x1], template, cv2.TM_CCOEFF_NORMED
        )
        _, score, _, _ = cv2.minMaxLoc(response)
        score = float(score)
        scores.append((name, score))
        weakest = min(weakest, score)
    return tuple(scores), weakest


def _combat_hud_scores(high_pass, profile):
    """Return the strongest compatible score for each required HUD anchor."""
    anchors = _COMBAT_HUD_ANCHORS.get(profile, ())
    if not anchors:
        return None
    alternatives = _COMBAT_HUD_FALLBACK_ANCHORS.get(profile, ())
    scores = []
    weakest = 1.0
    for anchor in anchors:
        name = anchor[0]
        candidates = (anchor,) + tuple(
            alternative for alternative in alternatives
            if alternative[0] == name
        )
        scored_candidates = []
        for candidate in candidates:
            scored = _combat_hud_anchor_scores(high_pass, (candidate,))
            if scored is not None:
                scored_candidates.append(scored)
        if not scored_candidates:
            return None
        best_scores, best_score = max(
            scored_candidates, key=lambda scored: scored[1]
        )
        scores.append(best_scores[0])
        weakest = min(weakest, best_score)
    return tuple(scores), weakest


@lru_cache(maxsize=1)
def _night_lift_lut():
    """Return a LUT that expands the shadow detail of a dark game frame."""
    values = np.arange(256, dtype=np.float32) / 255.0
    lifted = np.power(values, _HUD_NIGHT_GAMMA) * 255.0
    return np.clip(lifted + 0.5, 0, 255).astype(np.uint8)


def find_combat_hud(frame, threshold=_DEFAULT_HUD_THRESHOLD):
    """Return combat-HUD evidence, or ``None`` outside simplified combat.

    The fixed right-hand combat legend (and, for 16:9, the static left part of
    the bottom player status strip) must both match at one of their calibrated
    positions.  Different parts of the HUD may move or be occluded
    independently, so each anchor uses its strongest compatible observation.
    These anchors are absent from exploration, story, login and menu captures,
    so the auto-battle hold can fail closed instead of reacting to a
    reticle-like bright object while the player is simply walking around.
    """
    array = np.asarray(frame) if frame is not None else None
    if array is None or array.ndim < 2 or array.shape[0] < 2 or array.shape[1] < 2:
        return None
    original_size = (int(array.shape[1]), int(array.shape[0]))
    canvas = _prepare_frame(frame)
    if canvas is None:
        return None
    profile = _vision_profile(array)
    if profile not in _COMBAT_HUD_ANCHORS:
        return None
    gray = cv2.cvtColor(canvas, cv2.COLOR_BGR2GRAY)
    threshold = float(threshold)

    def match_gray(grayscale, preprocess):
        gray_float = grayscale.astype(np.float32)
        high_pass = gray_float - cv2.GaussianBlur(
            gray_float, (0, 0), _HUD_CONTRAST_SIGMA
        )
        scored = _combat_hud_scores(high_pass, profile)
        if scored is None:
            return None, 0.0
        scores, weakest = scored
        if weakest < threshold:
            return None, weakest
        return CombatHudMatch(
            confidence=weakest,
            scores=scores,
            frame_width=original_size[0],
            frame_height=original_size[1],
            preprocess=preprocess,
        ), weakest

    matched, raw_confidence = match_gray(gray, "normal")
    if matched is not None:
        return matched
    # Do not pay for a second pass when even the unmodified correlation is
    # almost zero; that is unrelated UI/scenery, not a dim combat HUD.
    if raw_confidence < _HUD_NIGHT_RETRY_FLOOR:
        return None
    lifted = cv2.LUT(gray, _night_lift_lut())
    matched, _ = match_gray(lifted, "night_gamma_lift")
    return matched


@lru_cache(maxsize=None)
def _pending_template(path):
    patch = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if patch is None:
        raise FileNotFoundError(f"pending target template is missing: {path}")
    local = patch.astype(np.float32)
    local = local - cv2.GaussianBlur(local, (0, 0), _PENDING_CONTRAST_SIGMA)
    norm = float(np.sqrt(np.sum(local * local)))
    if norm == 0.0:
        raise ValueError("pending target template has no contrast")
    return (local / norm).astype(np.float32)


def _pending_dot_area(canvas, gray, center_x, center_y):
    """Return the half-bright dot area when the candidate looks like the dot.

    ``None`` means that this location is scenery, a coloured HUD glyph, text
    or some other bright shape.  Geometry is measured in a small window only;
    rejecting a candidate here costs one cheap patch inspection before the
    response map is searched again.
    """
    radius = _PENDING_CORE_RADIUS
    height, width = gray.shape[:2]
    if center_y - radius < 0 or center_x - radius < 0:
        return None
    if center_y + radius >= height or center_x + radius >= width:
        return None
    patch = gray[center_y - radius:center_y + radius + 1,
                 center_x - radius:center_x + radius + 1]
    offsets = np.arange(-radius, radius + 1, dtype=np.float32)
    yy, xx = np.meshgrid(offsets, offsets, indexing="ij")
    distance_sq = xx * xx + yy * yy
    sample = _PENDING_CORE_SAMPLE_RADIUS
    core = gray[center_y - sample:center_y + sample + 1,
                center_x - sample:center_x + sample + 1]
    peak = float(np.percentile(core, 95))
    ring = patch[(distance_sq >= 11 * 11) & (distance_sq <= 14 * 14)]
    background = float(np.median(ring))
    contrast = peak - background
    if peak < _PENDING_MIN_PEAK or contrast < _PENDING_MIN_CONTRAST:
        return None
    bright = (distance_sq <= 12 * 12) & (
        patch >= background + contrast * _PENDING_HALF_BRIGHT
    )
    rows, columns = np.nonzero(bright)
    area = int(rows.size)
    if not _PENDING_MIN_AREA <= area <= _PENDING_MAX_AREA:
        return None
    extent_x = int(columns.max() - columns.min() + 1)
    extent_y = int(rows.max() - rows.min() + 1)
    if max(extent_x, extent_y) > _PENDING_MAX_EXTENT:
        return None
    if area / float(extent_x * extent_y) < _PENDING_MIN_FILL:
        return None
    colours = canvas[center_y - sample:center_y + sample + 1,
                     center_x - sample:center_x + sample + 1].astype(np.float32)
    brightness = gray[center_y - sample:center_y + sample + 1,
                      center_x - sample:center_x + sample + 1]
    selected = brightness >= np.percentile(brightness, _PENDING_CHROMA_PERCENTILE)
    mean_colour = colours[selected].mean(axis=0)
    if float(mean_colour.max() - mean_colour.min()) > _PENDING_MAX_CHROMA:
        return None
    return area


def _find_pending_with_template(canvas, gray, high_pass, template, threshold):
    """Match and validate one pending dot template on a prepared frame."""
    template_height, template_width = template.shape
    if gray.shape[0] < template_height or gray.shape[1] < template_width:
        return None
    response = cv2.matchTemplate(high_pass, template, cv2.TM_CCORR_NORMED)
    response_height, response_width = response.shape
    half_height, half_width = template_height // 2, template_width // 2
    # The location grid refers to the template's top-left corner.  Convert it
    # once into masks over the centre pixel so candidate points outside the
    # playfield, dark pixels and strongly coloured surfaces are skipped before
    # any patch-level shape analysis.
    centers = canvas[half_height:half_height + response_height,
                     half_width:half_width + response_width].astype(np.int16)
    bright_centers = gray[half_height:half_height + response_height,
                          half_width:half_width + response_width]
    left, top, right, bottom = _PENDING_SEARCH_REGION
    columns = np.arange(response_width, dtype=np.float32) + half_width
    rows = np.arange(response_height, dtype=np.float32) + half_height
    in_region = ((columns >= canvas.shape[1] * left) & (columns <= canvas.shape[1] * right))[None, :] & (
        (rows >= canvas.shape[0] * top) & (rows <= canvas.shape[0] * bottom)
    )[:, None]
    neutral = (centers.max(axis=2) - centers.min(axis=2)) <= _PENDING_MAX_CHROMA
    eligible = in_region & neutral & (bright_centers >= _PENDING_MIN_PEAK)
    search = np.where(eligible, response, -1.0).astype(np.float32)
    suppress = max(6, min(half_width, half_height) + 3)
    for _ in range(_PENDING_MAX_ATTEMPTS):
        _, best, _, location = cv2.minMaxLoc(search)
        best = float(best)
        if best < float(threshold):
            return None
        center_x = int(location[0]) + half_width
        center_y = int(location[1]) + half_height
        area = _pending_dot_area(canvas, gray, center_x, center_y)
        if area is not None:
            return location, template_width, template_height, best, float(area)
        left = max(0, int(location[0]) - suppress)
        right = min(response_width, int(location[0]) + suppress + 1)
        top = max(0, int(location[1]) - suppress)
        bottom = min(response_height, int(location[1]) + suppress + 1)
        search[top:bottom, left:right] = -1.0
    return None


def find_pending_marker(frame, threshold=_DEFAULT_PENDING_THRESHOLD):
    """Return the unlockable-target dot, or ``None`` when it is not visible.

    A small clean template is matched on the high-pass image, then every
    candidate must also be a bright, nearly neutral, compact round spot in the
    playfield.  The high-pass term keeps the signature stable across lighting
    changes; the shape and colour gates reject bright HUD icons, text and
    scenery highlights.  Auto Battle no longer uses this detector to gate
    attacks; it remains available for offline analysis and tests.
    """
    array = np.asarray(frame) if frame is not None else None
    if array is None or array.ndim < 2 or array.shape[0] < 2 or array.shape[1] < 2:
        return None
    original_size = (int(array.shape[1]), int(array.shape[0]))
    canvas = _prepare_frame(frame)
    if canvas is None:
        return None
    gray = cv2.cvtColor(canvas, cv2.COLOR_BGR2GRAY).astype(np.float32)
    high_pass = gray - cv2.GaussianBlur(gray, (0, 0), _PENDING_CONTRAST_SIGMA)
    profile = _vision_profile(array)
    marker = None
    for path in _template_paths(profile, "pending"):
        template = _pending_template(path)
        candidate = _find_pending_with_template(canvas, gray, high_pass, template, threshold)
        if candidate is None:
            continue
        location, template_width, template_height, best, area = candidate
        marker_candidate = _to_marker(
            location, template_width, template_height, best, area, original_size,
            (canvas.shape[1], canvas.shape[0]),
        )
        if marker is None or marker_candidate.confidence > marker.confidence:
            marker = marker_candidate
    return marker


@lru_cache(maxsize=None)
def _prompt_template(path):
    patch = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if patch is None:
        raise FileNotFoundError(f"prompt template is missing: {path}")
    gray = cv2.GaussianBlur(
        patch.astype(np.float32), (0, 0), _PROMPT_PREBLUR_SIGMA,
    )
    return gray - cv2.GaussianBlur(gray, (0, 0), _PROMPT_CONTRAST_SIGMA)


def _prompt_search_region(canvas_shape, region):
    """Convert relative region coordinates to a validated pixel rectangle."""
    if region is None:
        region = _DEFAULT_PROMPT_REGION
    try:
        left, top, right, bottom = (float(value) for value in region)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= left < right <= 1.0 and 0.0 <= top < bottom <= 1.0):
        return None
    height, width = canvas_shape[:2]
    x0 = max(0, min(width - 1, int(round(left * width))))
    y0 = max(0, min(height - 1, int(round(top * height))))
    x1 = max(x0 + 1, min(width, int(round(right * width))))
    y1 = max(y0 + 1, min(height, int(round(bottom * height))))
    return x0, y0, x1, y1


def _prompt_search_image(canvas, bounds):
    """High-pass the prompt neighbourhood only and return the search rectangle."""
    x0, y0, x1, y1 = bounds
    height, width = canvas.shape[:2]
    margin = _PROMPT_FILTER_MARGIN
    left = max(0, x0 - margin)
    top = max(0, y0 - margin)
    right = min(width, x1 + margin)
    bottom = min(height, y1 + margin)
    region = canvas[top:bottom, left:right]
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gray = cv2.GaussianBlur(gray, (0, 0), _PROMPT_PREBLUR_SIGMA)
    high_pass = gray - cv2.GaussianBlur(gray, (0, 0), _PROMPT_CONTRAST_SIGMA)
    return high_pass[y0 - top:y1 - top, x0 - left:x1 - left]


def prompt_region_from_config(config):
    """Return the configured prompt region, migrating the old wide default.

    Older task configs stored the full (0.2, 0.25, 0.8, 0.8) search area.  A
    default-only change does not update those saved values, so detect that
    exact tuple and save the tightened combat band back into the task config.
    User-customised regions other than the legacy default are left untouched.
    """
    region = tuple(float(config.get(key, default))
                   for key, default in zip(_PROMPT_REGION_KEYS, DEFAULT_PROMPT_REGION))
    if region == LEGACY_PROMPT_REGION:
        for key, value in zip(_PROMPT_REGION_KEYS, DEFAULT_PROMPT_REGION):
            config[key] = value
        return DEFAULT_PROMPT_REGION
    return region


def find_prompt(frame, kind, threshold=_DEFAULT_PROMPT_THRESHOLD, region=_DEFAULT_PROMPT_REGION):
    """Return a prompt icon match, ignoring the permanently visible HUD legend.

    The prompt is the *picture* of the right-click / Shift key above its label,
    not OCR text.  A Gaussian high-pass removes the changing scenery, then a
    normalised correlation compares local contrast.  Only the configured
    central-lower prompt band is searched, so both the permanent combat legend
    on the right edge and confirmation-dialog emblems above it are excluded.
    A candidate must also keep a minimum fraction of the template's local
    contrast: normalised correlation alone is fooled by very dim copies of the
    icon shown while the screen fades from black.
    """
    array = np.asarray(frame) if frame is not None else None
    if array is None or array.ndim < 2 or array.shape[0] < 2 or array.shape[1] < 2:
        return None
    original_size = (int(array.shape[1]), int(array.shape[0]))
    template_paths = _template_paths(_vision_profile(array), kind)
    canvas = _prepare_frame(frame)
    if canvas is None:
        return None
    bounds = _prompt_search_region(canvas.shape, region)
    if bounds is None:
        return None
    x0, y0, x1, y1 = bounds
    search = _prompt_search_image(canvas, bounds)
    best = None
    for path in template_paths:
        template = _prompt_template(path)
        template_height, template_width = template.shape[:2]
        if search.shape[0] < template_height or search.shape[1] < template_width:
            continue
        response = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, location = cv2.minMaxLoc(response)
        score = float(score)
        if score < float(threshold):
            continue
        # Break the brightness/contrast invariance of TM_CCOEFF_NORMED: compare
        # the local high-pass energy of the matched patch with the template's.
        patch = search[location[1]:location[1] + template_height,
                       location[0]:location[0] + template_width]
        template_contrast = float(template.std())
        if template_contrast > 0 and float(patch.std()) < template_contrast * _PROMPT_MIN_CONTRAST_RATIO:
            continue
        if best is None or score > best[0]:
            best = (score, location, template_width, template_height)
    if best is None:
        return None
    score, location, template_width, template_height = best
    found_x = x0 + int(location[0])
    found_y = y0 + int(location[1])
    canvas_width, canvas_height = canvas.shape[1], canvas.shape[0]
    scale_x = original_size[0] / canvas_width
    scale_y = original_size[1] / canvas_height
    return PromptMatch(
        x=int(round(found_x * scale_x)),
        y=int(round(found_y * scale_y)),
        width=max(1, int(round(template_width * scale_x))),
        height=max(1, int(round(template_height * scale_y))),
        confidence=score,
        frame_width=original_size[0],
        frame_height=original_size[1],
        kind=kind,
    )


def find_resolve_prompt(frame, threshold=_DEFAULT_PROMPT_THRESHOLD, region=_DEFAULT_PROMPT_REGION):
    """Find the central right-click + ``化解`` prompt icon."""
    return find_prompt(frame, "resolve", threshold=threshold, region=region)


def find_dodge_prompt(frame, threshold=_DEFAULT_PROMPT_THRESHOLD, region=_DEFAULT_PROMPT_REGION):
    """Find the central Shift keycap + ``闪避`` prompt icon."""
    return find_prompt(frame, "dodge", threshold=threshold, region=region)
