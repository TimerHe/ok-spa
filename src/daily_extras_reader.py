"""Conservative readings for optional daily sign-in, mail and forecast pages.

Sign-in keeps its visible-label OCR.  The mailbox has no reliable OCR label on
its Esc-menu envelope shortcut, and its greyed-out "领取全部" is still read by
OCR as actionable.  Mailbox navigation and button state therefore use small
grayscale crops calibrated against real 1920x1080 frames.  A template must be
the unique sufficiently strong match in its expected region; additionally the
claim-all tone has to agree with the matched state and with a bright per-mail
indicator remaining after all-mail claims.  Otherwise the reading is unknown
and no input is authorized.  The runner still captures fresh frames and asks
for stable agreement before clicking.

The optional fourteen-day forecast page has not been calibrated against real
16:9 frames yet, so ``forecast`` always reads ``None``: nothing about its
entry, title, button or thresholds is guessed.  The runner can only be
exercised with test doubles until those frames exist.
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from src.daily_rewards_reader import HEIGHT, RewardsReader, WIDTH, gray

SIGNIN_TITLE = "开幕签到"
SIGNIN_STATES = ("待领取", "已领取", "待签到")
SIGNIN_ACTIONS = ("领取", "立即领取")

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "assets" / "daily" / "templates"
_MAIL_TEMPLATES = {
    "mail_anchor": "sp_auto_mail_anchor_1920x1080_107_46.png",
    "mail_footer": "sp_auto_mail_footer_1920x1080_114_962.png",
    "all_text": "sp_auto_all_text_1920x1080_333_966.png",
    "all_off": "sp_auto_all_off_1920x1080_333_966.png",
    "all_dim": "sp_auto_all_dim_1920x1080_337_967.png",
    "single_on": "sp_auto_single_on_1920x1080_1658_968.png",
}

# Single envelope shortcut in the top bar of the Esc menu: 1920x1080 crop.
MAIL_ENTRY_TEMPLATE = (
    Path(__file__).resolve().parent.parent
    / "assets" / "daily" / "mail_entry_1920x1080.png"
)
MAIL_ENTRY_THRESHOLD = .86
MAIL_ENTRY_BOX = (.7109, .2639, .7735, .3403)  # x1, y1, x2, y2 as frame fractions


@lru_cache(maxsize=8)
def _mail_entry_template(width, height):
    raw = cv2.imread(str(MAIL_ENTRY_TEMPLATE), cv2.IMREAD_GRAYSCALE)
    if raw is None or raw.size == 0 or width <= 0 or height <= 0:
        return None
    tw = max(1, round(raw.shape[1] * width / 1920))
    th = max(1, round(raw.shape[0] * height / 1080))
    if (tw, th) == (raw.shape[1], raw.shape[0]):
        return np.ascontiguousarray(raw)
    return cv2.resize(raw, (tw, th), interpolation=cv2.INTER_AREA)


@lru_cache(maxsize=64)
def _template(key, width, height):
    raw = cv2.imread(str(_TEMPLATE_DIR / _MAIL_TEMPLATES[key]), cv2.IMREAD_GRAYSCALE)
    if raw is None or raw.size == 0 or min(raw.shape) < 4 or width <= 0 or height <= 0:
        return None
    tw = max(1, round(raw.shape[1] * width / 1920))
    th = max(1, round(raw.shape[0] * height / 1080))
    if (tw, th) == (raw.shape[1], raw.shape[0]):
        return np.ascontiguousarray(raw)
    template = cv2.resize(raw, (tw, th), interpolation=cv2.INTER_AREA)
    return template if min(template.shape) >= 4 else None


def _region(values, width, height):
    """Convert a canonical 1920x1080 region to clipped frame pixels."""
    x1, y1, x2, y2 = values
    return (max(0, round(x1 * width / 1920)), max(0, round(y1 * height / 1080)),
            min(width, round(x2 * width / 1920)), min(height, round(y2 * height / 1080)))


def template_point(image, key, region, threshold):
    """Return a unique template centre inside ``region``, otherwise ``None``.

    A second non-overlapping peak above the same threshold makes the reading
    ambiguous and therefore unusable for either a click or a state decision.
    """
    if image is None or getattr(image, "ndim", 0) not in (2, 3):
        return None
    height, width = image.shape[:2]
    template = _template(key, width, height)
    if template is None:
        return None
    th, tw = template.shape
    x1, y1, x2, y2 = _region(region, width, height)
    roi = gray(image)[y1:y2, x1:x2]
    if roi.shape[0] < th or roi.shape[1] < tw:
        return None
    scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
    scores = np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)
    covered = np.zeros(scores.shape, dtype=bool)
    peak = None
    for flat in np.argsort(scores.ravel())[::-1]:
        if float(scores.flat[flat]) < threshold:
            break
        y, x = np.unravel_index(int(flat), scores.shape)
        if covered[y, x]:
            continue
        if peak is not None:
            return None
        peak = (x, y)
        covered[
            max(0, y - th // 2):min(scores.shape[0], y + th // 2 + 1),
            max(0, x - tw // 2):min(scores.shape[1], x + tw // 2 + 1),
        ] = True
    if peak is None:
        return None
    x, y = peak
    return (round(x1 + x + tw / 2), round(y1 + y + th / 2))


def _hit(image, key, region, threshold):
    return template_point(image, key, region, threshold) is not None


def mail_entry_point(image):
    """Return the envelope shortcut centre in the Esc menu, or ``None``.

    The template is matched in grayscale over a narrow top-bar region. A
    missing asset, a weak peak, a ROI too small for the template, or a second
    non-overlapping peak above the same threshold all fail closed.
    """
    if image is None or getattr(image, "ndim", 0) not in (2, 3):
        return None
    height, width = image.shape[:2]
    template = _mail_entry_template(width, height)
    if template is None:
        return None
    th, tw = template.shape
    x1 = max(0, round(width * MAIL_ENTRY_BOX[0]))
    y1 = max(0, round(height * MAIL_ENTRY_BOX[1]))
    x2 = min(width, round(width * MAIL_ENTRY_BOX[2]))
    y2 = min(height, round(height * MAIL_ENTRY_BOX[3]))
    roi = gray(image)[y1:y2, x1:x2]
    if roi.shape[0] < th or roi.shape[1] < tw:
        return None
    scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
    scores = np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)
    covered = np.zeros(scores.shape, dtype=bool)
    peak = None
    for flat in np.argsort(scores.ravel())[::-1]:
        if float(scores.flat[flat]) < MAIL_ENTRY_THRESHOLD:
            break
        y, x = np.unravel_index(int(flat), scores.shape)
        if covered[y, x]:
            continue
        if peak is not None:
            return None
        peak = (x, y)
        covered[
            max(0, y - th // 2):min(scores.shape[0], y + th // 2 + 1),
            max(0, x - tw // 2):min(scores.shape[1], x + tw // 2 + 1),
        ] = True
    if peak is None:
        return None
    x, y = peak
    return (round(x1 + x + tw / 2), round(y1 + y + th / 2))

@dataclass(frozen=True)
class SignInSnapshot:
    """A stable-looking sign-in page reading; ``unknown`` never authorizes input."""

    kind: str
    point: tuple[int, int] | None = None
    ready_x: int | None = None
    states: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class MailSnapshot:
    """Mailbox state.  ``ready`` is the only value that offers a click target."""

    kind: str
    point: tuple[int, int] | None = None
    label: str = ""


@dataclass(frozen=True)
class ForecastSnapshot:
    """Fourteen-day forecast state.  ``ready`` is the only value offering a click."""

    kind: str
    point: tuple[int, int] | None = None
    label: str = ""


class DailyExtrasReader(RewardsReader):
    """Read sign-in by OCR and the mailbox by calibrated visual evidence."""

    def full_rows(self, image):
        return self.words(image, 0, 0, WIDTH, HEIGHT, .76, 1.0)

    def signin(self, image):
        """Return a sign-in snapshot, or ``None`` when this is not that page.

        Seven ordered card states are required.  Exactly one ``待领取`` card
        must have one matching claim button in its own column; otherwise the
        snapshot is ``unknown`` and the runner sends no input.
        """
        rows = self.full_rows(image)
        if not any(text == SIGNIN_TITLE for text, _, _ in rows):
            return None
        states = [
            (text, x, y) for text, x, y in rows
            if text in SIGNIN_STATES and 250 <= x <= 1250 and 320 <= y <= 690
        ]
        ordered = sorted(states, key=lambda item: item[1])
        states_key = tuple((text, x) for text, x, _ in ordered)
        if len(ordered) != 7:
            return SignInSnapshot("unknown", states=states_key)
        if any(b[1] - a[1] < 35 for a, b in zip(ordered, ordered[1:])):
            return SignInSnapshot("unknown", states=states_key)
        ready = [item for item in ordered if item[0] == "待领取"]
        if not ready:
            kind = "waiting" if any(text == "待签到" for text, _, _ in ordered) else "done"
            return SignInSnapshot(kind, states=states_key)
        if len(ready) != 1:
            return SignInSnapshot("unknown", states=states_key)
        _, ready_x, ready_y = ready[0]
        actions = [
            (x, y) for text, x, y in rows
            if text in SIGNIN_ACTIONS and abs(x - ready_x) <= 65
            and abs(y - ready_y) <= 170
        ]
        if len(actions) != 1:
            return SignInSnapshot("unknown", ready_x=ready_x, states=states_key)
        return SignInSnapshot("ready", point=actions[0], ready_x=ready_x, states=states_key)

    def mail(self, image):
        """Read the mailbox from its header/footer templates and claim-all tone."""
        if not _hit(image, "mail_anchor", (48, 22, 222, 115), .88):
            return None
        if not _hit(image, "mail_footer", (79, 939, 251, 1026), .85):
            return None
        ready = template_point(image, "all_text", (286, 942, 476, 1025), .87)
        dim = template_point(image, "all_off", (286, 942, 476, 1025), .83)
        dim = dim or template_point(image, "all_dim", (291, 941, 461, 1024), .85)
        height, width = image.shape[:2]
        x1, y1, x2, y2 = _region((298, 965, 326, 999), width, height)
        if x2 <= x1 or y2 <= y1:
            return MailSnapshot("unknown")
        luminance = float(image[y1:y2, x1:x2, :3].mean())
        if ready is not None and dim is None and luminance > 160:
            return MailSnapshot("ready", point=ready, label="领取全部")
        if ready is None and dim is not None and luminance < 92:
            # A per-message claim control can remain bright after all-read only.
            if _hit(image, "single_on", (1540, 938, 1840, 1027), .87):
                return MailSnapshot("unknown")
            return MailSnapshot("done")
        return MailSnapshot("unknown")

    def forecast(self, image):
        """Read the fourteen-day forecast page, or ``None`` when unconfirmed.

        There are no real 16:9 frames of this page yet, so its entry, title,
        claim button, regions and thresholds are not guessed here.  Until a
        future change calibrates them from real frames (2304x1296 preferred,
        1920x1080 and at least 1280x720), this method never recognizes the
        page: it returns ``None``, so neither navigation nor the runner can
        send a click for the forecast step.
        """
        return None

    def menu_entry(self, image, kind):
        """Locate an unambiguous city-events or mailbox entry in the Esc menu.

        The real Esc menu labels the sign-in hub 城中大事.  The previous
        generic 活动/活动中心 guesses could match an unrelated entry; the
        sign-in task never reached a verified page with those labels.
        """
        if kind not in ("signin", "mail") or not self.is_menu(gray(image)):
            return None
        rows = self.full_rows(image)
        if kind == "signin":
            candidates = [
                (x, y) for text, x, y in rows
                if text == "城中大事" and 90 <= x <= 470 and 310 <= y <= 510
            ]
        else:
            return mail_entry_point(image)
        return candidates[0] if len(candidates) == 1 else None

    def signin_tab(self, image):
        """Locate a unique 开幕签到 entry on the city-events hub.

        The hub's parent-tab wording is not assumed: only the task's own
        visible title is required.  ``signin`` is checked before this method,
        so the title on an already-open sign-in page is never clicked.
        """
        rows = self.full_rows(image)
        candidates = [
            (x, y) for text, x, y in rows
            if text == SIGNIN_TITLE and 20 <= x <= 1200 and 100 <= y <= 650
        ]
        return candidates[0] if len(candidates) == 1 else None
