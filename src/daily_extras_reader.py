"""Conservative readings for the optional daily activity and mail pages.

The activity page (城中大事) is read from visible Chinese labels.  Its former
separate 开幕签到 and 十四日推演 pages are one page in the current client: the
same 待领取 label marks every claimable reward there.  Only an explicit
「待领取」 in the reward grid offers a click target; already claimed, future
（待签到 / 明日可领） and unrecognized cards never do.  The 待签到 label is only
a waiting marker, never a claim button.

The mailbox has no reliable OCR label on its Esc-menu envelope shortcut, and
its greyed-out "领取全部" is still read by OCR as actionable.  Mailbox
navigation and button state therefore use small grayscale crops calibrated
against real 1920x1080 frames.  A template must be the unique sufficiently
strong match in its expected region; additionally the claim-all tone has to
agree with the matched state and with a bright per-mail indicator remaining
after all-mail claims.  Otherwise the reading is unknown and no input is
authorized.  The runner still captures fresh frames and asks for stable
agreement before clicking.
"""
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from src.daily_rewards_reader import HEIGHT, RewardsReader, WIDTH, gray

ACTIVITY_TITLE = "城中大事"
ACTIVITY_READY = "待领取"
ACTIVITY_DONE = ("已领取", "已签到")
ACTIVITY_WAITING = ("待签到", "明日可领")
ACTIVITY_STATES = (ACTIVITY_READY, *ACTIVITY_DONE, *ACTIVITY_WAITING)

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


def same_activity_cell(a, b):
    return abs(a[0] - b[0]) <= 24 and abs(a[1] - b[1]) <= 24


def _activity_cells(labels):
    """Group identical done labels only when every pair fits the same cell."""
    cells = []
    for text, x, y in labels:
        point = (x, y)
        nearby = [
            (name, points) for name, points in cells
            if (text in ACTIVITY_DONE or name in ACTIVITY_DONE)
            and any(same_activity_cell(point, other) for other in points)
        ]
        if not nearby:
            cells.append((text, [point]))
            continue
        name, points = nearby[0]
        if (len(nearby) != 1 or text != name
                or not all(same_activity_cell(point, other) for other in points)):
            return None
        points.append(point)
    return cells


@dataclass(frozen=True)
class ActivitySnapshot:
    """A stable-looking activity-page reading; ``unknown`` never authorizes input.

    ``states`` carries only the ordered label texts, so harmless OCR jitter in
    pixel positions cannot prevent two frames from agreeing.  ``ready_points``
    and ``done_cells`` are excluded from equality. Preserve all OCR centres in
    each done cell so grouping cannot widen the tolerance for a receipt.
    """

    kind: str
    ready_points: tuple[tuple[int, int], ...] = field(default=(), compare=False)
    states: tuple[str, ...] = ()
    done_cells: tuple[tuple[tuple[int, int], ...], ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class MailSnapshot:
    """Mailbox state.  ``ready`` is the only value that offers a click target."""

    kind: str
    point: tuple[int, int] | None = None
    label: str = ""


class DailyExtrasReader(RewardsReader):
    """Read the activity page by OCR and the mailbox by calibrated visual evidence."""

    def full_rows(self, image):
        return self.words(image, 0, 0, WIDTH, HEIGHT, .76, 1.0)

    def activity(self, image):
        """Return an activity-page snapshot, or ``None`` when this is not that page.

        The title must sit in the top-left header of the 城中大事 page (the
        same wording is also an Esc-menu entry elsewhere, so coordinates are
        required).  Reward labels are read only from the right-hand reward
        grid.  Every explicit 待领取 label there is a target, in reading
        order; duplicated/overlapping targets make the whole reading unknown.
        """
        rows = self.full_rows(image)
        if not any(text == ACTIVITY_TITLE and x <= 350 and y <= 100
                   for text, x, y in rows):
            return None
        labels = sorted(
            ((text, x, y) for text, x, y in rows
             if text in ACTIVITY_STATES and 640 <= x <= 1260 and 240 <= y <= 700),
            key=lambda item: (item[2], item[1]),
        )
        ready = [(x, y) for text, x, y in labels if text == ACTIVITY_READY]
        cells = _activity_cells(labels)
        if cells is None or any(abs(x - other_x) <= 30 and abs(y - other_y) <= 30
                                for index, (x, y) in enumerate(ready)
                                for other_x, other_y in ready[index + 1:]):
            return ActivitySnapshot("unknown", states=tuple(text for text, _, _ in labels))
        states = tuple(text for text, _ in cells)
        done = tuple(tuple(points) for text, points in cells if text in ACTIVITY_DONE)
        if not ready:
            if any(text in ACTIVITY_WAITING for text in states):
                kind = "waiting"
            elif any(text in ACTIVITY_DONE for text in states):
                kind = "done"
            else:
                kind = "unknown"
            return ActivitySnapshot(kind, states=states, done_cells=done)
        return ActivitySnapshot("ready", ready_points=tuple(ready), states=states, done_cells=done)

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

    def menu_entry(self, image, kind):
        """Locate an unambiguous 城中大事 or mailbox entry in the Esc menu.

        The real Esc menu labels the activity hub 城中大事.  Generic 活动 /
        活动中心 guesses could match an unrelated entry and are not accepted.
        """
        if kind not in ("activity", "mail") or not self.is_menu(gray(image)):
            return None
        rows = self.full_rows(image)
        if kind == "activity":
            candidates = [
                (x, y) for text, x, y in rows
                if text == "城中大事" and 90 <= x <= 470 and 310 <= y <= 510
            ]
        else:
            return mail_entry_point(image)
        return candidates[0] if len(candidates) == 1 else None
