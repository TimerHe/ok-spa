"""Story dialogue recognition shared by the automatic story trigger task.

The visual anchors and OCR rules are calibrated for this project's
2560x1440-normalized screenshots and ok-script Box/OCR interfaces.
"""

from dataclasses import dataclass, field
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from src.template_vision import best_template_match


STORY_CANVAS_WIDTH = 2560
STORY_CANVAS_HEIGHT = 1440
STORY_CANVAS_SIZE = (STORY_CANVAS_WIDTH, STORY_CANVAS_HEIGHT)

# Anchor thresholds calibrated against the 16:9 screenshots in tests/images.
TALK_TIP_THRESHOLD = 0.79
TALK_PAUSE_THRESHOLD = 0.78
TALK_ARROWS_THRESHOLD = 0.81
EXPLORATION_ANCHOR_THRESHOLD = 0.77

# Public OCR text groups (whitespace is stripped before matching).
SKIP_TEXTS = frozenset(("跳过", "跳过剧情", "跳过动画", "跳过对话", "跳过Esc", "Esc跳过"))
DIALOGUE_STATUS_TEXTS = frozenset((
    "自动", "自动播放", "对话记录", "历史对话", "回顾",
    "对话回顾", "对话历史", "自动对话",
))
CONTINUE_TEXTS = frozenset((
    "继续对话", "点击继续", "点击屏幕继续", "点击空白处继续", "下一句", "点击推进",
))
CONFIRM_TEXTS = frozenset(("确定", "确认", "确认跳过"))
# 首次点击跳过按钮后，游戏会先进入“剧情梗概”页；该页右下方同样有明确的
# “跳过剧情”按钮，左边则保留“继续观看”。它和“确定/确认”弹窗是两种不同的
# 二次确认界面，不能只认 CONFIRM_TEXTS。
SYNOPSIS_TITLE_TEXTS = frozenset(("剧情梗概",))
SYNOPSIS_CONTINUE_TEXTS = frozenset(("继续观看",))
SYNOPSIS_SKIP_TEXTS = frozenset(("跳过剧情",))
UNSAFE_STORY_TEXT = re.compile(r"支付|购买|消耗|解锁|充值|兑换")

STORY_OCR_TEXT_THRESHOLD = 0.83

# (left, top, right, bottom, resize_scale) in the normalized 2560x1440 canvas.
STORY_TEXT_TOP_REGIONS = (
    (0, 0, 860, 235, 0.8),
    (1630, 0, 2560, 235, 0.8),
)
STORY_TEXT_BOTTOM_REGION = (340, 1020, 2540, 1440, 0.69)
STORY_TEXT_MID_REGION = (1340, 490, 2480, 1030, 0.65)
# 二次确认阶段需要完整覆盖“剧情梗概”标题（y≈368..431）和下方按钮
# （y≈1098..1152）。旧区域上下都截断了按钮/标题，导致真实确认页读不到目标。
STORY_TEXT_PENDING_REGION = (480, 320, 2100, 1210, 0.75)
# “跳过剧情”确认按钮在画布右下方；用位置约束排除标题、正文或首次跳过提示。
SYNOPSIS_SKIP_MIN_X = int(STORY_CANVAS_WIDTH * 0.55)
SYNOPSIS_SKIP_MIN_Y = int(STORY_CANVAS_HEIGHT * 0.65)

# filename, (left, top, right, bottom) search window in normalized pixels.
_ANCHOR_SPECS = {
    "arrows": ("dialogue_arrows.png", (2360, 30, 2540, 180)),
    "pause": ("dialogue_pause.png", (2230, 30, 2370, 180)),
    "tip": ("dialogue_tip.png", (1210, 1250, 1350, 1400)),
    "hud": ("exploration_hud.png", (1710, 90, 1850, 190)),
    "esc": ("exploration_esc.png", (2340, 90, 2540, 190)),
}

_ANCHOR_THRESHOLDS = {
    "arrows": TALK_ARROWS_THRESHOLD,
    "pause": TALK_PAUSE_THRESHOLD,
    "tip": TALK_TIP_THRESHOLD,
    "hud": EXPLORATION_ANCHOR_THRESHOLD,
    "esc": EXPLORATION_ANCHOR_THRESHOLD,
}


@dataclass(frozen=True)
class StoryText:
    """One OCR word, with x/y at its center in normalized canvas pixels."""

    text: str
    x: int
    y: int
    width: int = 0
    height: int = 0
    confidence: float = 1.0


@dataclass(frozen=True)
class StoryTarget:
    """A safe click target in normalized 2560x1440 coordinates.

    A zero width/height means click the exact (x, y) point (it becomes a
    one-pixel Box because ok-script forbids zero-sized boxes); template and
    OCR targets retain their size so ok-script can click their center.
    """

    kind: str
    x: int
    y: int
    width: int = 0
    height: int = 0
    confidence: float = 1.0
    stage: str = ""


@dataclass(frozen=True)
class StoryVisualResult:
    exploration: bool
    target: Optional[StoryTarget]
    scores: Dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class StoryTextDecision:
    target: Optional[StoryTarget]
    label: str


def normalize_story_frame(frame: np.ndarray) -> np.ndarray:
    """Return a 3-channel BGR ndarray resized to the calibration canvas."""
    if not isinstance(frame, np.ndarray) or frame.size == 0 or frame.ndim not in (2, 3):
        raise ValueError("story frame must be a non-empty 2D/3D image array")
    image = frame
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    elif image.shape[2] == 4:
        image = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    elif image.shape[2] == 1:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    elif image.shape[2] != 3:
        raise ValueError(f"unsupported story frame channel count: {image.shape[2]}")
    if image.shape[1] != STORY_CANVAS_WIDTH or image.shape[0] != STORY_CANVAS_HEIGHT:
        image = cv2.resize(image, STORY_CANVAS_SIZE)
    return image


def story_gray(normalized_bgr: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(normalized_bgr, cv2.COLOR_BGR2GRAY)


def clean_story_text(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def clean_story_texts(texts: Iterable[StoryText]) -> List[Tuple[str, StoryText]]:
    cleaned: List[Tuple[str, StoryText]] = []
    for word in texts or ():
        value = clean_story_text(word.text)
        if value:
            cleaned.append((value, word))
    return cleaned


class StoryVision:
    """Template-anchor detector for dialogue advancement and skip prompts."""

    def __init__(self, anchor_dir: Optional[Path] = None):
        self.anchor_dir = Path(anchor_dir) if anchor_dir is not None else (
            Path(__file__).resolve().parents[1] / "assets" / "story"
        )
        self._templates: Dict[str, np.ndarray] = {}

    def _template(self, filename: str) -> np.ndarray:
        cached = self._templates.get(filename)
        if cached is not None:
            return cached
        template = cv2.imread(str(self.anchor_dir / filename), cv2.IMREAD_GRAYSCALE)
        if template is None or template.size == 0:
            raise FileNotFoundError(f"missing story anchor template: {self.anchor_dir / filename}")
        self._templates[filename] = template
        return template

    def _best(self, gray: np.ndarray, key: str) -> Tuple[float, int, int]:
        filename, (left, top, right, bottom) = _ANCHOR_SPECS[key]
        template = self._template(filename)
        roi = gray[top:bottom, left:right]
        if roi.ndim != 2 or roi.shape[0] < template.shape[0] or roi.shape[1] < template.shape[1]:
            return -1.0, 0, 0
        result = best_template_match(roi, template, threshold=_ANCHOR_THRESHOLDS[key])
        if result is None or not np.isfinite(result.score):
            return -1.0, 0, 0
        return float(result.score), int(result.x), int(result.y)

    def scan(self, gray: np.ndarray, *, skip_enabled: bool) -> StoryVisualResult:
        arrows, sx, sy = self._best(gray, "arrows")
        pause, _, _ = self._best(gray, "pause")
        tip, tx, ty = self._best(gray, "tip")
        hud, _, _ = self._best(gray, "hud")
        esc, _, _ = self._best(gray, "esc")
        scores = {"arrows": arrows, "pause": pause, "tip": tip, "hud": hud, "esc": esc}

        # In free-roaming exploration the HUD/ESC anchors are visible together;
        # skip running OCR there so this always-enabled trigger stays cheap.
        if hud > EXPLORATION_ANCHOR_THRESHOLD and esc > EXPLORATION_ANCHOR_THRESHOLD:
            return StoryVisualResult(exploration=True, target=None, scores=scores)

        next_target = lambda: StoryTarget(
            kind="next", x=1228 + tx, y=1270 + ty, confidence=tip, stage="dialogue advance click",
        )
        if arrows > TALK_ARROWS_THRESHOLD and (
            pause > TALK_PAUSE_THRESHOLD or tip > TALK_TIP_THRESHOLD
        ):
            if skip_enabled:
                return StoryVisualResult(
                    exploration=False,
                    target=StoryTarget(
                        kind="skip", x=2390 + sx, y=54 + sy, confidence=arrows,
                        stage="story skip control click",
                    ),
                    scores=scores,
                )
            if tip > TALK_TIP_THRESHOLD:
                return StoryVisualResult(exploration=False, target=next_target(), scores=scores)
            return StoryVisualResult(exploration=False, target=None, scores=scores)

        if pause > TALK_PAUSE_THRESHOLD and tip > TALK_TIP_THRESHOLD:
            return StoryVisualResult(exploration=False, target=next_target(), scores=scores)
        return StoryVisualResult(exploration=False, target=None, scores=scores)


def _word_target(kind: str, word: StoryText, stage: str = "") -> StoryTarget:
    return StoryTarget(
        kind=kind,
        x=word.x,
        y=word.y,
        width=word.width,
        height=word.height,
        confidence=word.confidence,
        stage=stage,
    )


def classify_story_texts(
    top: Sequence[StoryText] = (),
    bottom: Sequence[StoryText] = (),
    mid: Sequence[StoryText] = (),
    *,
    skip_enabled: bool = False,
    pending: bool = False,
) -> StoryTextDecision:
    """Classify OCR words into a safe target using the reference precedence.

    `top` covers the two top regions; `mid` covers both center choices and,
    while `pending`, the skip-confirmation dialog.
    """
    if pending:
        if not skip_enabled:
            return StoryTextDecision(None, "waiting_for_skip_confirmation")
        middle = clean_story_texts(mid)
        message = "".join(text for text, _ in middle)
        confirmed = [
            word for text, word in middle
            if text in CONFIRM_TEXTS and word.y > 710
        ]
        description_ok = "跳过" in message and any(
            word in message for word in ("剧情", "对话", "动画")
        )
        if (
            description_ok
            and len(confirmed) == 1
            and not UNSAFE_STORY_TEXT.search(message)
        ):
            return StoryTextDecision(
                _word_target("confirm", confirmed[0], "skip confirmation OCR click"),
                "confirm_skip_story",
            )
        # 真实跳过流程的第二页是“剧情梗概”：上方有标题，下方并排“继续观看”
        # 与“跳过剧情”。按钮文字本身就是“跳过剧情”，并不属于 CONFIRM_TEXTS；
        # 旧逻辑因此会一直等待，绿色点击框随后消失，剧情停在梗概页。
        synopsis_skip_hits = [
            word for text, word in middle
            if text in SYNOPSIS_SKIP_TEXTS
            and word.x >= SYNOPSIS_SKIP_MIN_X
            and word.y >= SYNOPSIS_SKIP_MIN_Y
        ]
        synopsis_context = any(
            text in SYNOPSIS_TITLE_TEXTS or text in SYNOPSIS_CONTINUE_TEXTS
            for text, _ in middle
        )
        if (
            synopsis_context
            and len(synopsis_skip_hits) == 1
            and not UNSAFE_STORY_TEXT.search(message)
        ):
            return StoryTextDecision(
                _word_target(
                    "confirm", synopsis_skip_hits[0], "story synopsis skip OCR click",
                ),
                "confirm_skip_story_synopsis",
            )
        return StoryTextDecision(None, "waiting_for_skip_confirmation")

    cleaned_top = clean_story_texts(top)
    skip_hits = [word for text, word in cleaned_top if text in SKIP_TEXTS]
    # A pending confirmation must be explicitly acknowledged by its OCR button;
    # never continue by clicking an unrelated first-step skip control.
    if skip_enabled and len(skip_hits) == 1:
        return StoryTextDecision(
            _word_target("skip", skip_hits[0], "story skip OCR click"),
            "skip_story",
        )

    dialogue = any(text in DIALOGUE_STATUS_TEXTS for text, _ in cleaned_top)
    cleaned_bottom = clean_story_texts(bottom)
    continue_hits = [word for text, word in cleaned_bottom if text in CONTINUE_TEXTS]
    if (dialogue or skip_hits) and continue_hits:
        return StoryTextDecision(
            _word_target("next", continue_hits[0], "dialogue advance OCR click"),
            "advance_dialogue",
        )

    subtitles = [
        word for text, word in cleaned_bottom if len(text) >= 4 and word.y > 1050
    ]
    if dialogue and subtitles:
        cleaned_mid = clean_story_texts(mid)
        if any(len(text) >= 2 and word.x > 1440 for text, word in cleaned_mid):
            # Choice menus must be selected by the player; pressing Space here
            # could confirm an unintended/reward-spending option.
            return StoryTextDecision(None, "dialogue_options_waiting_for_manual_choice")
        return StoryTextDecision(
            _word_target("space", subtitles[0], "dialogue subtitle space"),
            "dialogue_subtitle",
        )
    return StoryTextDecision(
        None,
        "dialogue_waiting_for_prompt" if dialogue else "waiting_for_story_controls",
    )
