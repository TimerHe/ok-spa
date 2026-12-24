"""OCR reader for the City Estate ordinary-income panel (16:9, Simplified Chinese).

All search rectangles and click points are expressed on a 1920x1080 reference
client area. They still need a first run on this repository's real game capture
before the claim option is enabled. The reader never invents missing numbers.
"""
import re
from unicodedata import normalize

import cv2
from ok import Box

from src.estate import (ASSIST, CITY, EMPTY, ESTATE, HOME, INCOME, MENU, ONE_KEY,
                        REPORT, UNKNOWN, EstateReading, EstateView)
from src.frame_geometry import (
    FrameGeometryError,
    REF_HEIGHT,
    REF_WIDTH,
    client_area,
    geometry_of,
    resize_reference,
)

INCOME_BUTTON = (317, 96, 428, 129)
CITY_BUTTON = (318, 552, 507, 623)
ESTATE_BUTTON = (414, 556, 631, 619)
ASSIST_PROMPT_REGION = (1520, 140, 1810, 200)
ASSIST_BUTTON_REGION = (1780, 125, 1900, 215)
# Distance of the circular button centre from the prompt's left edge, in
# prompt-box widths.  In the 58 reference frame the prompt spans 204 px and
# the button centre is about 269 px to the right of its left edge.
ASSIST_BUTTON_OFFSET = 1.32
REPORT_TITLE_REGION = (780, 170, 1130, 300)
ONE_KEY_REGION = (1080, 940, 1330, 1040)


def client(frame):
    """Return a 1920x1080 BGR image, or None for a non-16:9 client area."""
    try:
        image = client_area(frame, inset_sides=True)
    except FrameGeometryError:
        return None
    return resize_reference(
        image[:, :, :3],
        interpolation=cv2.INTER_CUBIC,
        always=True,
    )


def _unique(items):
    return items[0] if len(items) == 1 else None


def _center(box):
    return box.x + box.width / 2, box.y + box.height / 2


def numbers(words, left, top, right, bottom):
    values = [
        int(box.name.replace(",", "")) for box in words
        if left < _center(box)[0] < right and top < _center(box)[1] < bottom
        and re.fullmatch(r"\d{1,3}(?:,\d{3})+|\d{1,9}", box.name)
    ]
    return _unique(values)


def button_point(words, label, target):
    left, top, right, bottom = target
    points = [
        (round(_center(box)[0]), round(_center(box)[1]))
        for box in words
        if box.name == label and left < _center(box)[0] < right
        and top < _center(box)[1] < bottom
    ]
    return _unique(points)


def _canonical_label(text):
    return "".join(text.replace(",", "").replace("，", "").split())


def assist_prompt_button(words):
    """Centre of the circular button to the right of the unique assist prompt."""
    boxes = [box for box in words
             if _canonical_label(box.name) == _canonical_label(ASSIST)]
    box = _unique(boxes)
    if box is None:
        return None
    point = (round(box.x + box.width * ASSIST_BUTTON_OFFSET), round(_center(box)[1]))
    left, top, right, bottom = ASSIST_BUTTON_REGION
    if not (left < point[0] < right and top < point[1] < bottom):
        return None
    return point


def milestone_layout_unknown(words):
    """The milestone panel is mid-rearrange: neither its claim label nor its lower rows exist."""
    return not any(box.name == "可获得奖励" for box in words) and not any(box.y > 286 for box in words)


class EstateReader:
    """Scans one captured frame and returns an :class:`EstateReading`.

    ``task`` needs ``ocr(frame=..., threshold=...)`` and ``next_frame()``.
    """

    def __init__(self, task, threshold=0.75):
        self.task = task
        self.threshold = float(threshold)
        self.last_geometry = None

    def _scan(self, image, x, y, right, bottom, zoom=2, pad=False):
        part = image[y:bottom, x:right]
        dx, dy = (10, 5) if pad else (0, 0)
        if pad:
            part = cv2.copyMakeBorder(part, dy, dy, dx, dx, cv2.BORDER_REPLICATE)
        part = cv2.resize(part, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
        found = []
        for box in self.task.ocr(frame=part, threshold=self.threshold) or ():
            text = "".join(normalize("NFKC", box.name or "").split())
            found.append(Box(x - dx + box.x / zoom, y - dy + box.y / zoom,
                             box.width / zoom, box.height / zoom,
                             box.confidence, text))
        return found

    @staticmethod
    def _names(words):
        return {box.name for box in words}

    def _read_assist_report(self, image):
        if "协助报告" not in self._names(self._scan(image, *REPORT_TITLE_REGION)):
            return None
        buttons = self._scan(image, *ONE_KEY_REGION, zoom=1.4)
        return EstateReading(EstateView(REPORT),
                             {ONE_KEY: button_point(buttons, ONE_KEY, ONE_KEY_REGION)})

    def read(self, frame=None):
        if frame is None:
            frame = self.task.next_frame()
        if frame is None:
            return EstateReading(EstateView(), reason="capture")
        image = client(frame)
        if image is None:
            return EstateReading(EstateView(), reason="aspect")
        self.last_geometry = geometry_of(image)
        try:
            return self._read_client(image)
        except (cv2.error, IndexError, ValueError) as error:
            return EstateReading(EstateView(), reason=f"reader_error:{type(error).__name__}")

    def _read_client(self, image):
        panel = self._scan(image, 16, 32, 490, 251)
        title = self._names(box for box in panel if box.y < 86)
        if "城市地产" not in title:
            report = self._read_assist_report(image)
            if report is not None:
                return report
            buttons = self._scan(image, 238, 385, 811, 660, 1.4)
            button_names = self._names(buttons)
            if "城中动向" in title:
                if "地产" in button_names:
                    return EstateReading(
                        EstateView(CITY), {"地产": button_point(buttons, "地产", ESTATE_BUTTON)})
                return EstateReading(EstateView(), reason="city_button")
            if "城中动向" in button_names and {"待办事项", "背包"} <= button_names:
                return EstateReading(
                    EstateView(MENU),
                    {"城中动向": button_point(buttons, "城中动向", CITY_BUTTON)})
            hud = self._scan(image, 20, 10, 380, 230)
            corner = self._scan(image, 1700, 0, 1915, 150)
            if "H" in self._names(hud) and self._names(corner) & {"Esc", "Alt"}:
                return EstateReading(EstateView(HOME))
            return EstateReading(EstateView(), reason="page_unrecognized")

        if "城中动向" in title:
            return EstateReading(EstateView(), reason="page_transition")

        def bright(x, y, right, bottom):
            return int((image[y:bottom, x:right].min(axis=2) > 214).sum())

        # Dark frames still OCR their underlying labels; income-flight animation
        # covers the normally dark progress bars.
        if bright(107, 42, 227, 88) < 60 or bright(145, 139, 221, 167) < 20:
            return EstateReading(EstateView(), reason="panel_loading")
        if bright(267, 165, 424, 190) > 210 or bright(48, 165, 210, 187) > 340:
            return EstateReading(EstateView(), reason="panel_animating")

        labels = [box.name for box in panel if 94 < _center(box)[1] < 131]
        timers = [match.groups() for text in labels
                  if (match := re.fullmatch(r"(\d{1,2}):([0-5]\d)后可领取收益", text))]
        ready = "当前可领取" in labels
        conflict = len(timers) > 1 or (ready and any("后可" in text or ":" in text for text in labels))
        if not ready and not timers and not conflict:
            return EstateReading(EstateView(), reason="claim_labels")
        cooldown = (int(timers[0][0]) * 60 + int(timers[0][1])
                    if len(timers) == 1 else None)

        side = self._scan(image, 22, 246, 482, 512, 1.65)
        plan = self._scan(image, 810, 10, 1120, 215)
        if "里程碑" not in self._names(side) or "计划阶段" not in self._names(plan):
            return EstateReading(EstateView(), reason="panel_titles")
        if milestone_layout_unknown(side):
            # A frame taken while the milestone panel is rearranging can show
            # the unchanged labels but not their real layout; never claim from it.
            return EstateReading(EstateView(), reason="milestone_layout")

        wallet = self._scan(image, 1420, 25, 1740, 110, 2.5)
        balance = tuple(numbers(wallet, x, 39, right, 82)
                        for x, right in ((1460, 1587), (1612, 1735)))

        amounts, rates = [], []
        for x, right in ((78, 230), (300, 437)):
            value = numbers(panel, x, 135, right, 171)
            if value is None:
                zoomed = self._scan(image, x, 133, right, 170, 3, pad=True)
                value = numbers(zoomed, x, 135, right, 171)
            if (value is None and bright(x, 138, right, 168) > 20
                    and bright(x, 138, right - 35, 168) < 12):
                value = self._read_zero(image, x, right)
            amounts.append(value)
            rates.append(_unique([
                int(match[1]) for box in panel
                if x < _center(box)[0] < right and box.y > 171
                and (match := re.fullmatch(r"\+?(\d{1,6})/分钟", box.name))
            ]))

        if cooldown is not None and None in rates:
            return EstateReading(EstateView(), reason="rate_obscured")

        income_point = button_point(panel, INCOME, INCOME_BUTTON) if ready else None
        view = EstateView(ESTATE, tuple(amounts), tuple(rates), balance,
                          ready, cooldown, conflict)
        buttons = {INCOME: income_point}
        assist_point = assist_prompt_button(self._scan(image, *ASSIST_PROMPT_REGION))
        if assist_point is not None:
            buttons[ASSIST] = assist_point
        return EstateReading(view, buttons)

    def _read_zero(self, image, x, right):
        """Single-zero fallback: one high-confidence '0' row, never an inferred zero."""
        line = image[133:170, x:right]
        line = cv2.copyMakeBorder(line, 5, 5, 10, 10, cv2.BORDER_REPLICATE)
        line = cv2.resize(line, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        rows = [box for box in self.task.ocr(frame=line, threshold=0.93) or ()
                if box.confidence >= 0.93]
        if len(rows) == 1 and rows[0].name == "0":
            return 0
        return None
