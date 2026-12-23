"""Vision for the daily reward pages (城中漫游 / 侦探行令 / 阶段计划).

The page layout follows the 1280x720 normalized viewport used by the upstream
ok-sp daily route.  ``assets/daily/ui.npz`` keeps only the public game-UI
template patches needed to locate controls (todo/roam tabs, reward red dots,
one-click buttons, Esc-menu entries); no upstream code is included.

Every helper is a pure reading of one frame.  The runner decides what to click
and re-reads a fresh frame before sending any input.
"""
from functools import lru_cache
from pathlib import Path
import re
from unicodedata import normalize as _unicode_normalize

import cv2
import numpy as np

from src.frame_geometry import FrameGeometryError, attach_geometry, client_area, geometry_of

WIDTH = 1280
HEIGHT = 720
PASS = ("pass_tasks", "pass_track")
TEMPLATES_PATH = Path(__file__).resolve().parent.parent / "assets" / "daily" / "ui.npz"

# Keycap crops used by world_key.  Alt is contextual and Tab drops below the
# match cutoff after some UI pages close, while H stays sharp on real world
# captures (and is absent from menu/receipt captures).
_KEYCAPS = {
    "mini_alt": (5, 4, 37, 15),
    "mini_tab": (58, 4, 84, 16),
    "mini_h": (40, 5, 53, 19),
}
_WORLD_KEYS = ("mini_h",)

# The 1920x1080 client resampled to 1280x720 keeps the Tab keycap at .844-.850
# on real world captures; receipt and menu captures stay below .32.
_KEYCAP_MATCH = .80


def normalize_frame(frame):
    """Return a BGR 1280x720 client image, or None when the frame is unusable."""
    if frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3:
        return None
    try:
        client = client_area(frame, inset_sides=True)
    except FrameGeometryError:
        return None
    height, width = client.shape[:2]
    image = client[:, :, :3]
    if image.dtype != np.uint8:
        image = np.clip(image, 0, 255).astype(np.uint8)
    if (width, height) != (WIDTH, HEIGHT):
        image = cv2.resize(image, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
    return attach_geometry(np.ascontiguousarray(image), geometry_of(client))


def gray(image):
    return image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def number(text):
    """Normalize OCR punctuation the same way the progress regex expects."""
    return re.sub(r"\s+", "", text).replace("×", "x").replace("X", "x").replace("：", ":")


@lru_cache(maxsize=4)
def load_templates(path=TEMPLATES_PATH):
    return Templates(path)


class Templates:
    """Grayscale template patches with their 1280x720 anchor positions."""

    def __init__(self, path=TEMPLATES_PATH):
        with np.load(path, allow_pickle=False) as data:
            self.bank = {name: np.ascontiguousarray(data[name]) for name in data.files}
        self.keycaps = {}
        for name, (x1, y1, x2, y2) in _KEYCAPS.items():
            template = np.ascontiguousarray(self.bank[name][y1:y2, x1:x2])
            x, y = (int(v) for v in self.bank["xy_" + name])
            self.keycaps[name] = (template, (x + x1, y + y1))

    def visible(self, g, key, q=0.77, box=None, *, dimmed=False):
        template = self.bank[key]
        h, w = template.shape
        if box is None:
            x, y = (int(v) for v in self.bank["xy_" + key])
            box = (max(0, x - 5), max(0, y - 5), x + w + 5, y + h + 5)
        return self._visible(g, template, box, q, dimmed)

    def _visible(self, g, template, box, threshold, dimmed=False):
        h, w = template.shape
        x, y, right, bottom = (int(v) for v in box)
        x, y = max(0, x), max(0, y)
        roi = g[y:bottom, x:right]
        if roi.shape[0] < h or roi.shape[1] < w:
            return False
        _, value, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED))
        # Correlation alone also matches a disabled or dimmed control behind a modal.
        if value < threshold:
            return False
        patch = roi[v:v + h, u:u + w]
        if dimmed:
            return .18 * template.std() < patch.std() < .72 * template.std()
        return patch.std() > template.std() * .72 and patch.max() >= template.max() * .74

    def locate(self, g, key, box, q=0.73):
        template = self.bank[key] if isinstance(key, str) else key
        return self._locate(g, template, box, q)

    def _locate(self, g, template, box, threshold):
        h, w = template.shape
        x, y, right, bottom = (int(v) for v in box)
        x, y = max(0, x), max(0, y)
        roi = g[y:bottom, x:right]
        if roi.shape[0] < h or roi.shape[1] < w:
            return None
        _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED))
        if score >= threshold and roi[v:v + h, u:u + w].std() >= max(4, .43 * template.std()):
            return x + u + w // 2, y + v + h // 2
        return None

    def world_key(self, g, key):
        if self.visible(g, key, .70):
            return True
        template, (x, y) = self.keycaps[key]
        h, w = template.shape
        box = (max(0, x - 5), max(0, y - 5), x + w + 5, y + h + 5)
        return self._visible(g, template, box, _KEYCAP_MATCH)

    @staticmethod
    def red(img, x, y, size=7):
        part = img[max(0, y - size):y + size + 1, max(0, x - size):x + size + 1]
        if part.ndim != 3 or part.shape[2] < 3:
            return False
        b, g, r = cv2.split(part[:, :, :3])
        return int(np.count_nonzero((r > 183) & (g < 112) & (b < 98))) >= 8


class RewardsReader:
    """Reads reward-page state from one 1280x720 color frame.

    ``task`` is only needed for OCR (the finished-task rows on 城中漫游); it
    must provide ``ocr(frame=..., threshold=...)`` returning ``Box`` objects.
    """

    def __init__(self, task=None, templates=None, templates_path=TEMPLATES_PATH):
        self.task = task
        self.tpl = templates if templates is not None else load_templates(templates_path)

    # ---- navigation -------------------------------------------------
    def scene(self, img):
        g = gray(img)
        has = self.tpl.visible
        # Newer clients show a much larger 已获得 title instead of the old
        # got + dismiss pair.  Both are receipts and use the same dismissal.
        if has(g, "got_large", .74) or (has(g, "got") and has(g, "dismiss", .68)):
            return "got"
        if has(g, "pass_tasks") and has(g, "task_tab", .70):
            return "pass_tasks"
        if has(g, "pass_track") and has(g, "track_tab", .70):
            return "pass_track"
        if has(g, "pass_up", .79):
            return "pass_up"
        if has(g, "todo", .70):
            if has(g, "roam") and has(g, "levels", .68):
                return "roam"
            return "todo"
        if has(g, "plan") and has(g, "plan_bar"):
            return "plan"
        return ""

    def world(self, g):
        # The Alt keycap is only shown while a contextual prompt exists.  On
        # real world captures it is frequently absent while H and Tab remain;
        # requiring it made _home believe it was still on a menu and toggle Esc.
        return all(self.tpl.world_key(g, key) for key in _WORLD_KEYS)

    def is_menu(self, g):
        return self.tpl.visible(g, "menu_pass") or self.tpl.visible(g, "menu_plan")

    def menu_point(self, g, key):
        if key not in ("pass", "plan") or not self.is_menu(g):
            return None
        template = self.tpl.bank["menu_" + key]
        x, y = (int(v) for v in self.tpl.bank["xy_menu_" + key])
        h, w = template.shape
        box = (x - 17, y - 15, x + w + 17, y + h + 19)
        for scale in (1., .85, .70, .55):
            t = template if scale == 1. else cv2.resize(
                template, None, fx=1, fy=scale, interpolation=cv2.INTER_AREA)
            point = self.tpl._locate(g, t, box, .74)
            if point:
                return point
        return None

    # ---- 城中漫游 ---------------------------------------------------
    def finished_task(self, img):
        """Return (name, x, y) for the first ready row, () if none, None if unsure."""
        if self.scene(img) != "roam":
            return None
        g = gray(img)
        claim = self.tpl.bank["roam_claim"]
        scores = cv2.matchTemplate(g[193:575, 990:1066], claim, cv2.TM_CCOEFF_NORMED)
        hits = np.where(scores.max(axis=1) >= .83)[0]
        if not len(hits):
            return ()
        y = int(hits[0]) + 193 + claim.shape[0] // 2
        # A 前往 button occupies the same slot before completion; require the
        # bright 领取 button and its own points badge before trusting OCR.
        if not 231 <= y <= 532 or g[y - 13:y + 14, 1004:1052].mean() < 140:
            return None
        if not self.tpl.locate(g, "roam_pts", (815, y - 23, 872, y + 24), .80):
            return None
        try:
            rows = self.words(img, 354, y - 48, 697, y + 48, .78, 2.5)
        except RuntimeError:
            # OCR is not available: the row is present but cannot be named.
            return None
        names = [s for s, x, v in rows if 12 <= y - v <= 32 and 362 <= x < 636]
        progress = [number(s) for s, x, v in rows if 17 <= v - y <= 38 and 365 <= x < 530]
        if len(names) != 1 or len(progress) != 1:
            return None
        if not re.fullmatch(r"进度([1-9]\d{0,2})/\1", progress[0]):
            return None
        return names[0], 1028, round(y / 4) * 4

    def milestone(self, img):
        if self.scene(img) != "roam":
            return None
        g = gray(img)
        for i in range(5):
            y = 459 - round(i * 57.5)
            if self.tpl.red(img, 235, y - 14) and self.tpl.visible(g, "gift", .67, (194, y - 23, 245, y + 24)):
                return 20 * (i + 1), 219, y
        return ()

    def collected(self, img, tier):
        y = 459 - round((tier // 20 - 1) * 57.5)
        return (self.scene(img) == "roam"
                and self.tpl.visible(gray(img), "check", .73, (194, y - 23, 245, y + 24))
                and not self.tpl.red(img, 235, y - 14))

    def activity_step(self, img):
        """Prefer any remaining red dot. The 100-point tick is final even above 100."""
        target = self.milestone(img)
        if target == () and self.collected(img, 100):
            return "complete"
        return target

    # ---- 侦探行令 / 阶段计划 ---------------------------------------
    def pass_reward(self, img, tab):
        """() when the tab has no red dot, the 一键收取 point when ready, None if unsure."""
        if tab not in PASS or self.scene(img) != tab:
            return None
        dot = self.tpl.red(img, 615 if tab == "pass_tasks" else 555, 18, 9)
        if not dot:
            return ()
        return self.tpl.locate(gray(img), "pass_all", (814, 630, 1266, 688), .84)

    def stage_rewards(self, img):
        """Every red-dotted 领取 button on the Stage Plan page, left to right.

        ``None`` when the frame is not the Stage Plan page and ``()`` when no
        claim is ready.  Several completed stages can be claimable at once, so
        every template peak is checked instead of only the strongest match.
        """
        if self.scene(img) != "plan":
            return None
        g = gray(img)
        template = self.tpl.bank["plan_claim"]
        h, w = template.shape
        x, y, right, bottom = (22, 510, 1245, 615)
        roi = g[y:bottom, x:right]
        if roi.shape[0] < h or roi.shape[1] < w:
            return ()
        scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
        floor = max(4, .43 * template.std())
        points = []
        while True:
            _, score, _, (u, v) = cv2.minMaxLoc(scores)
            if score < .82:
                break
            # Hide this peak and its slopes so the next-best button is read next.
            scores[max(0, v - h // 2):v + h // 2 + 1,
                   max(0, u - w // 2):u + w // 2 + 1] = -1
            if roi[v:v + h, u:u + w].std() < floor:
                continue
            cx, cy = x + u + w // 2, y + v + h // 2
            if self.tpl.red(img, cx + 101, cy - 269, 12):
                points.append((cx, cy))
        return tuple(sorted(points))

    def stage_reward(self, img):
        points = self.stage_rewards(img)
        if points is None:
            return None
        return points[0] if points else ()

    # ---- OCR --------------------------------------------------------
    def words(self, image, x, y, right, bottom, threshold=.83, scale=1.0):
        if self.task is None:
            raise RuntimeError("OCR task is not attached")
        roi = image[y:bottom, x:right]
        if roi.ndim == 2:
            roi = cv2.cvtColor(roi, cv2.COLOR_GRAY2BGR)
        if scale != 1.0:
            # INTER_AREA is the right filter for shrinking; for magnification
            # it just replicates edges and starves thin strokes such as the
            # large 默契等级 digit, so OCR keeps missing it. Use cubic.
            interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
            roi = cv2.resize(roi, None, fx=scale, fy=scale, interpolation=interpolation)
        found = self.task.ocr(frame=np.ascontiguousarray(roi), threshold=threshold) or ()
        rows = []
        for box in found:
            text = re.sub(r"\s+", "", _unicode_normalize("NFKC", box.name or ""))
            cx = x + (box.x + box.width / 2) / scale
            cy = y + (box.y + box.height / 2) / scale
            rows.append((text, round(cx), round(cy)))
        return rows
