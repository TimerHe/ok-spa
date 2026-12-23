"""Original, theme-aware presentation widgets for the gacha analysis page.

These widgets render local aggregate data only. The artwork under ``icons/gacha``
is original monochrome line art for ok-spa; no game artwork or third-party UI
assets are downloaded, scraped, or bundled.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen,
    QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ok.ui.qt.kit import Card, Label
from ok.ui.qt.kit.feedback import Pill
from ok.ui.qt.kit.icons import tinted_icon
from ok.ui.qt.kit.theme import theme

from src.ui_text import tr as _tr

UNKNOWN = "—"
_ICON_DIR = Path(__file__).resolve().parent.parent / "icons" / "gacha"

# (light-mode main, light-mode bright), (dark-mode main, dark-mode bright).
# Main tones are used for line icons and figures; bright tones give gradients
# enough body without using official character colors or portraits.
_TONE_SPECS = {
    "gold": (("#A36200", "#D99713"), ("#F2C15C", "#FFDB7C")),
    "violet": (("#6653C8", "#8B77E8"), ("#B4A8FF", "#8275E5")),
    "blue": (("#2E6FCB", "#4F90E4"), ("#7DB4FF", "#4B89D9")),
    "teal": (("#147F70", "#20AA91"), ("#54D6C0", "#2DA58E")),
    "rose": (("#B84976", "#DC6B96"), ("#F18CB8", "#C95F86")),
}

_POOL_VISUALS = {
    "2001": ("character", "gold"),
    "1001": ("constellation", "blue"),
    "3001": ("motive", "violet"),
    "1002": ("prism", "teal"),
    "4001": ("debut", "rose"),
}


def tone_main(tone: str) -> QColor:
    """Primary icon/figure color, adapted to the active theme."""

    if tone == "accent":
        return QColor(theme.color("accent"))
    if tone in ("success", "warning", "danger"):
        return QColor(theme.color(tone))
    spec = _TONE_SPECS.get(tone)
    if spec is not None:
        return QColor(spec[1][0] if theme.is_dark() else spec[0][0])
    return QColor(theme.color("text_secondary"))


def tone_bright(tone: str) -> QColor:
    """Lighter companion for gradients and badges."""

    if tone == "accent":
        return QColor(theme.color("accent")).lighter(130)
    if tone in ("success", "warning", "danger"):
        return QColor(theme.color(tone)).lighter(125)
    spec = _TONE_SPECS.get(tone)
    if spec is not None:
        return QColor(spec[1][1] if theme.is_dark() else spec[0][1])
    return QColor(theme.color("text_secondary"))


def tone_soft(tone: str, alpha: float | None = None) -> QColor:
    color = tone_main(tone)
    color.setAlphaF(0.16 if theme.is_dark() else 0.10) if alpha is None else color.setAlphaF(alpha)
    return color


def tone_foreground(tone: str) -> QColor:
    if tone == "neutral":
        return QColor(theme.color("text"))
    return tone_main(tone)


@lru_cache(maxsize=384)
def _glyph(name: str, color_name: str, pixels: int, dpr: float) -> QPixmap:
    source = QIcon(str(_ICON_DIR / f"{name}.svg"))
    return tinted_icon(source, QColor(color_name)).pixmap(QSize(pixels, pixels), dpr)


def _draw_glyph(painter: QPainter, name: str, rect: QRectF, color: QColor, dpr: float) -> None:
    pixels = max(1, round(rect.width()))
    color_name = color.name(QColor.NameFormat.HexArgb)
    pixmap = _glyph(name, color_name, pixels, round(dpr, 2))
    painter.drawPixmap(QPointF(rect.left(), rect.top()), pixmap)


def format_metric(value) -> str:
    if value is None:
        return UNKNOWN
    return f"{float(value):.2f}"


def pool_icon(pool_id: str) -> str:
    return _POOL_VISUALS.get(str(pool_id), ("star", "accent"))[0]


def pool_tone(pool_id: str) -> str:
    return _POOL_VISUALS.get(str(pool_id), ("star", "accent"))[1]


def pool_subtitle(stats: dict) -> str:
    hard = stats.get("hard_pity")
    if stats.get("pool_id") == "4001":
        return _tr("首演角色 · {n} 抽上限", "Debut character · {n}-pull limit").format(n=hard or 50)
    if stats.get("has_up"):
        if stats.get("kind") == "character":
            return _tr("限定角色 · {n} 抽保底", "Limited character · {n}-pull pity").format(n=hard)
        return _tr("限定动机 · {n} 抽保底", "Limited motive · {n}-pull pity").format(n=hard)
    if stats.get("kind") == "character":
        return _tr("常驻角色 · {n} 抽保底", "Standard character · {n}-pull pity").format(n=hard)
    return _tr("常驻动机 · {n} 抽保底", "Standard motive · {n}-pull pity").format(n=hard)


def pity_card_stats(stats: dict) -> tuple[str, str, float, str]:
    """Return compact (value, caption, progress ratio, tone) for a pool card.

    The detailed ``pity_text`` remains the exportable/table representation. On
    the narrow cards a long qualification becomes a short caption, while the
    underlying uncertainty is still visible instead of being rounded away.
    """

    status = stats.get("status", "empty")
    if status == "invalid":
        return (
            _tr("记录异常", "Invalid records"),
            _tr("请检查导入记录", "Check imported records"),
            0.0, "danger",
        )
    if status == "empty":
        return UNKNOWN, _tr("当前垫抽", "Current pity"), 0.0, "neutral"
    hard = stats.get("hard_pity")
    count = int(stats.get("current_pity") or 0)
    if status == "debut_limit":
        return (
            _tr("已满 {n} 抽", "{n}-pull limit").format(n=hard or 50),
            _tr("首演池不再累计", "Debut pool complete"),
            1.0, "warning",
        )
    ratio = min(1.0, max(0.0, count / hard)) if hard else 0.0
    if status == "lower_bound":
        return f"≥{count}", _tr("缺更早记录", "Partial history"), ratio, "warning"
    value = f"{count} / {hard}" if hard else str(count)
    return value, _tr("当前垫抽", "Current pity"), ratio, "gold"


def event_result(event: dict) -> tuple[str, str]:
    """Return the outcome wording and a kit Pill tone."""

    if event.get("limited"):
        if event.get("is_up"):
            return _tr("UP", "UP"), "accent"
        # Light-theme warning text on its tinted fill is only about 4:1.
        # Danger keeps this explicit negative outcome legible (>5:1) on both
        # surface tones, while the row itself keeps its independent violet tone.
        return _tr("未UP", "Off-rate"), "danger"
    return _tr("常驻", "Standard"), "neutral"


def event_tone(event: dict) -> str:
    if event.get("limited"):
        return "gold" if event.get("is_up") else "violet"
    return "teal"


def item_icon_name(item_type: str) -> str:
    text = str(item_type or "")
    return "motive" if ("动机" in text or "motive" in text.lower()) else "character"


def event_initial(name: str) -> str:
    text = str(name or "").strip()
    return text[:1].upper() if text else "★"


class GachaIconTile(QWidget):
    """A softly tinted rounded tile with a theme-colored original line icon."""

    def __init__(self, icon_name: str, tone: str = "accent", size: int = 44, parent=None):
        super().__init__(parent)
        self._icon_name = icon_name
        self._tone = tone
        self._size = size
        self.setFixedSize(size, size)
        theme.changed.connect(self.update)

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        border = QColor(tone_main(self._tone))
        border.setAlphaF(0.26)
        painter.setPen(QPen(border, 1))
        painter.setBrush(tone_soft(self._tone))
        painter.drawRoundedRect(rect, self._size * 0.28, self._size * 0.28)
        glyph = round(self._size * 0.53)
        offset = (self._size - glyph) / 2.0
        _draw_glyph(
            painter, self._icon_name, QRectF(offset, offset, glyph, glyph),
            tone_main(self._tone), self.devicePixelRatioF(),
        )
        painter.end()


class GachaToneLabel(QLabel):
    """A compact label whose foreground follows the same palette as the cards."""

    def __init__(self, text: str, tone: str = "neutral", pixel_size: int = 21,
                 weight: QFont.Weight = QFont.Weight.DemiBold, parent=None):
        super().__init__(text, parent)
        self._tone = tone
        font = self.font()
        font.setPixelSize(pixel_size)
        font.setWeight(weight)
        self.setFont(font)
        theme.changed.connect(self._sync_color)
        self._sync_color()

    def _sync_color(self) -> None:
        self.setStyleSheet(f"color: {tone_foreground(self._tone).name()};")


class GachaProgressBar(QWidget):
    """A slim rounded track used for pity progress."""

    def __init__(self, ratio: float = 0.0, tone: str = "gold", height: int = 5, parent=None):
        super().__init__(parent)
        self._ratio = 0.0
        self._tone = tone
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.set_progress(ratio, tone)
        theme.changed.connect(self.update)

    @property
    def ratio(self) -> float:
        return self._ratio

    def set_progress(self, ratio: float, tone: str | None = None) -> None:
        self._ratio = min(1.0, max(0.0, float(ratio or 0.0)))
        if tone is not None:
            self._tone = tone
        self.update()

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        radius = rect.height() / 2.0
        track = QColor(theme.color("border"))
        track.setAlphaF(0.72 if theme.is_dark() else 0.9)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(rect, radius, radius)
        if self._ratio > 0:
            width = max(rect.height(), rect.width() * self._ratio)
            fill = QRectF(rect.left(), rect.top(), min(width, rect.width()), rect.height())
            gradient = QLinearGradient(fill.left(), 0, fill.right(), 0)
            gradient.setColorAt(0.0, tone_bright(self._tone))
            gradient.setColorAt(1.0, tone_main(self._tone))
            painter.setBrush(gradient)
            painter.drawRoundedRect(fill, radius, radius)
        painter.end()


class GachaHero(QWidget):
    """A dark, jewel-toned title banner with original vector ticket artwork."""

    def __init__(self, title: str, body: str, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(166)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 20, 210, 23)
        layout.setSpacing(3)

        self.eyebrow_label = QLabel("SILVER PALACE   /   GACHA INSIGHTS", self)
        eyebrow_font = self.eyebrow_label.font()
        eyebrow_font.setPixelSize(10)
        eyebrow_font.setWeight(QFont.Weight.Bold)
        eyebrow_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.25)
        self.eyebrow_label.setFont(eyebrow_font)
        self.eyebrow_label.setStyleSheet("color: #F4D486;")
        self.eyebrow_label.setWordWrap(True)
        layout.addWidget(self.eyebrow_label)

        self.title_label = QLabel(title, self)
        title_font = self.title_label.font()
        title_font.setPixelSize(28)
        title_font.setWeight(QFont.Weight.DemiBold)
        self.title_label.setFont(title_font)
        self.title_label.setStyleSheet("color: #FFFFFF;")
        self.title_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        layout.addSpacing(4)

        self.body_label = QLabel(body, self)
        body_font = self.body_label.font()
        body_font.setPixelSize(13)
        self.body_label.setFont(body_font)
        self.body_label.setWordWrap(True)
        self.body_label.setStyleSheet("color: rgba(238, 237, 255, 220);")
        self.body_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.body_label)

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        shape = QPainterPath()
        shape.addRoundedRect(rect, 20, 20)

        backdrop = QLinearGradient(rect.topLeft(), rect.bottomRight())
        backdrop.setColorAt(0.0, QColor("#241A4F"))
        backdrop.setColorAt(0.55, QColor("#1B183A"))
        backdrop.setColorAt(1.0, QColor("#19152E"))
        painter.fillPath(shape, QBrush(backdrop))
        painter.save()
        painter.setClipPath(shape)

        violet_glow = QRadialGradient(QPointF(rect.width() * 0.78, rect.height() * 0.35), rect.width() * 0.38)
        violet_glow.setColorAt(0.0, QColor(111, 93, 230, 105))
        violet_glow.setColorAt(1.0, QColor(111, 93, 230, 0))
        painter.fillRect(rect, QBrush(violet_glow))
        gold_glow = QRadialGradient(QPointF(rect.width() - 92, rect.height() * 0.62), 112)
        gold_glow.setColorAt(0.0, QColor(255, 192, 92, 58))
        gold_glow.setColorAt(1.0, QColor(255, 192, 92, 0))
        painter.fillRect(rect, QBrush(gold_glow))

        for fx, fy, radius, alpha in (
            (0.52, 0.20, 1.1, 86), (0.61, 0.77, 1.4, 72), (0.70, 0.18, 1.0, 95),
            (0.80, 0.72, 1.1, 76), (0.91, 0.23, 1.3, 88), (0.96, 0.80, 1.0, 70),
            (0.47, 0.72, 0.9, 55),
        ):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 240, 204, alpha))
            painter.drawEllipse(QPointF(rect.left() + rect.width() * fx, rect.top() + rect.height() * fy), radius, radius)

        center = QPointF(rect.right() - 100, rect.center().y())
        painter.save()
        painter.translate(center)
        painter.rotate(-18)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 30), 1.1))
        painter.drawEllipse(QPointF(0, 0), 88, 39)
        painter.setPen(QPen(QColor(247, 211, 136, 68), 1.2))
        painter.drawEllipse(QPointF(0, 0), 94, 45)
        painter.restore()

        dpr = self.devicePixelRatioF()
        painter.save()
        painter.translate(center)
        painter.rotate(13)
        painter.setPen(QPen(QColor(255, 255, 255, 46), 1))
        painter.setBrush(QColor(255, 255, 255, 15))
        painter.drawRoundedRect(QRectF(-42, -46, 84, 98), 12, 12)
        painter.restore()

        painter.save()
        painter.translate(center)
        painter.rotate(-10)
        ticket = QRectF(-37, -48, 74, 96)
        gold = QLinearGradient(ticket.topLeft(), ticket.bottomRight())
        gold.setColorAt(0.0, QColor("#FFE0A1"))
        gold.setColorAt(0.42, QColor("#F1BC57"))
        gold.setColorAt(1.0, QColor("#C58119"))
        painter.setPen(QPen(QColor(255, 248, 222, 155), 1.2))
        painter.setBrush(gold)
        painter.drawRoundedRect(ticket, 12, 12)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(92, 55, 5, 76), 1))
        painter.drawRoundedRect(ticket.adjusted(5.5, 5.5, -5.5, -5.5), 8, 8)
        _draw_glyph(painter, "star", QRectF(-20, -25, 40, 40), QColor("#4A2A05"), dpr)
        dot_pen = QPen(QColor(92, 55, 5, 115), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(dot_pen)
        painter.drawLine(QPointF(-13, 24), QPointF(13, 24))
        painter.drawLine(QPointF(-8, 30), QPointF(8, 30))
        painter.restore()

        _draw_glyph(painter, "spark", QRectF(center.x() + 58, center.y() - 76, 21, 21), QColor("#F7DA93"), dpr)
        _draw_glyph(painter, "spark", QRectF(center.x() - 92, center.y() + 48, 15, 15), QColor("#B8AEFF"), dpr)
        painter.restore()

        edge = QColor(255, 255, 255, 26)
        painter.setPen(QPen(edge, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(shape)
        painter.end()


class GachaSectionHeader(QWidget):
    """A section heading with icon, supporting caption and optional count."""

    def __init__(self, title: str, caption: str, icon_name: str, tone: str = "accent", parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 4, 2, 0)
        layout.setSpacing(10)
        layout.addWidget(GachaIconTile(icon_name, tone, 34, self))
        texts = QVBoxLayout()
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(0)
        self.title_label = Label(title, "subtitle", self)
        self.caption_label = Label(caption, "caption", self)
        self.caption_label.setWordWrap(True)
        texts.addWidget(self.title_label)
        texts.addWidget(self.caption_label)
        layout.addLayout(texts, 1)
        self.count_pill = Pill("", "neutral", self)
        self.count_pill.setVisible(False)
        layout.addWidget(self.count_pill, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_count(self, text: str) -> None:
        self.count_pill.setText(text)
        self.count_pill.setVisible(bool(text))


class GachaMetricCard(Card):
    """An overview statistic with a tinted icon tile and readable value."""

    def __init__(self, caption: str, icon_name: str, tone: str, parent=None):
        super().__init__(parent)
        self.setObjectName("gachaMetricCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 13, 14, 14)
        layout.setSpacing(2)
        icon_row = QHBoxLayout()
        icon_row.setContentsMargins(0, 0, 0, 0)
        icon_row.addWidget(GachaIconTile(icon_name, tone, 42, self))
        icon_row.addStretch(1)
        layout.addLayout(icon_row)
        layout.addSpacing(5)
        self.caption_label = Label(caption, "caption", self, word_wrap=True)
        self.caption_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.caption_label)
        self.value_label = Label(UNKNOWN, "display", self, word_wrap=True)
        self.value_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.value_label)

    def set_caption(self, text: str) -> None:
        self.caption_label.setText(text)


class GachaPoolCard(QWidget):
    """A rich summary card for one pool: averages, pity and visible progress."""

    def __init__(self, stats: dict, parent=None):
        super().__init__(parent)
        self.stats = stats
        self._tone = pool_tone(stats.get("pool_id", ""))
        self._hover = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(174)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        theme.changed.connect(self.update)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(7)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)
        header.addWidget(GachaIconTile(pool_icon(stats.get("pool_id", "")), self._tone, 40, self))
        names = QVBoxLayout()
        names.setContentsMargins(0, 0, 0, 0)
        names.setSpacing(0)
        self.name_label = Label(str(stats.get("pool_name") or UNKNOWN), "strong", self, word_wrap=True)
        self.subtitle_label = Label(pool_subtitle(stats), "caption", self, word_wrap=True)
        names.addWidget(self.name_label)
        names.addWidget(self.subtitle_label)
        header.addLayout(names, 1)
        self.pulls_badge = Pill(
            _tr("{n} 抽", "{n} pulls").format(n=stats.get("pulls", 0)), "neutral", self,
        )
        # A Pill defaults to a shrinkable Maximum policy. Inside a narrow pool
        # card that can cut off the count, so reserve its intrinsic width.
        self.pulls_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        header.addWidget(self.pulls_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(header)

        value, caption, ratio, pity_tone = pity_card_stats(stats)
        metrics = QHBoxLayout()
        metrics.setContentsMargins(0, 0, 0, 0)
        metrics.setSpacing(10)
        metrics.addWidget(self._metric(
            _tr("平均出金", "Avg / 5★"), format_metric(stats.get("average_five_stars")), "gold", self,
        ), 1)
        metrics.addWidget(self._metric(
            _tr("平均UP", "Avg / UP"), format_metric(stats.get("average_up_five_stars")), "violet", self,
        ), 1)
        metrics.addWidget(self._metric(caption, value, pity_tone, self), 1)
        outer.addLayout(metrics)

        self.pity_bar = GachaProgressBar(ratio, pity_tone, 5, self)
        outer.addSpacing(1)
        outer.addWidget(self.pity_bar)
        parts = [_tr("五星 {n}", "5★ {n}").format(n=stats.get("five_stars", 0))]
        if stats.get("has_up"):
            parts.append(_tr("UP {n}", "UP {n}").format(n=stats.get("up_five_stars", 0)))
        parts.append(_tr("四星 {n}", "4★ {n}").format(n=stats.get("four_stars", 0)))
        self.counts_label = Label("   ·   ".join(parts), "caption", self, word_wrap=True)
        self.counts_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        outer.addWidget(self.counts_label)

    def _metric(self, caption: str, value: str, tone: str, parent) -> QWidget:
        box = QWidget(parent)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        value_label = GachaToneLabel(value, tone, 21, parent=box)
        value_label.setWordWrap(True)
        caption_label = Label(caption, "caption", box, word_wrap=True)
        value_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        caption_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(value_label)
        layout.addWidget(caption_label)
        box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        return box

    def enterEvent(self, event):  # noqa: N802 - Qt override
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 - Qt override
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fill = QColor(theme.color("surface"))
        if self._hover:
            tint = tone_main(self._tone)
            fill = QColor(
                round(fill.red() * 0.96 + tint.red() * 0.04),
                round(fill.green() * 0.96 + tint.green() * 0.04),
                round(fill.blue() * 0.96 + tint.blue() * 0.04),
            )
        border = QColor(tone_main(self._tone) if self._hover else theme.color("border"))
        border.setAlphaF(0.62 if self._hover else (0.72 if theme.is_dark() else 0.95))
        painter.setPen(QPen(border, 1.0 if self._hover else 0.9))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 16, 16)
        painter.end()


class GachaItemToken(QWidget):
    """A self-contained monogram tile with a small item-type badge.

    The official history feed does not provide local portraits. A tinted
    monogram keeps each five-star recognizable without inventing or scraping
    artwork, while the corner badge still identifies characters and motives.
    """

    def __init__(self, name: str, item_type: str, tone: str, size: int = 46, parent=None):
        super().__init__(parent)
        self._initial = event_initial(name)
        self._item_type = item_type
        self._tone = tone
        self._size = size
        self.setFixedSize(size, size)
        theme.changed.connect(self.update)

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0.0, tone_bright(self._tone))
        gradient.setColorAt(1.0, tone_main(self._tone))
        painter.setPen(QPen(QColor(255, 255, 255, 52), 1))
        painter.setBrush(gradient)
        painter.drawRoundedRect(rect, self._size * 0.29, self._size * 0.29)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 24))
        painter.drawEllipse(QPointF(self._size * 0.78, self._size * 0.20), self._size * 0.26, self._size * 0.26)

        font = QFont(self.font())
        font.setPixelSize(round(self._size * 0.42))
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, 242))
        painter.drawText(rect.adjusted(0, -2, 0, -2), Qt.AlignmentFlag.AlignCenter, self._initial)

        badge_size = self._size * 0.40
        badge_rect = QRectF(
            self._size - badge_size - 2, self._size - badge_size - 2, badge_size, badge_size,
        )
        painter.setPen(QPen(QColor(255, 255, 255, 74), 1))
        painter.setBrush(QColor(24, 23, 42, 205))
        painter.drawEllipse(badge_rect)
        glyph = badge_size * 0.66
        _draw_glyph(
            painter, item_icon_name(self._item_type),
            QRectF(
                badge_rect.center().x() - glyph / 2, badge_rect.center().y() - glyph / 2,
                glyph, glyph,
            ),
            QColor("#FFFFFF"), self.devicePixelRatioF(),
        )
        painter.end()


class GachaEventRow(QWidget):
    """One five-star record, readable as a card rather than a raw table row."""

    def __init__(self, event: dict, hard_pity: int | None = None, parent=None):
        super().__init__(parent)
        # ``QWidget.event`` is a virtual method; storing the record under that
        # name would shadow Qt's dispatcher and break layout creation.
        self.record = event
        self._tone = event_tone(event)
        self._hover = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(76)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        theme.changed.connect(self.update)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 9, 10, 10)
        outer.setSpacing(6)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(GachaItemToken(
            event.get("name", ""), event.get("item_type", ""), self._tone, 46, self,
        ))

        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(1)
        info.addWidget(Label(str(event.get("name") or UNKNOWN), "strong", self))
        meta = "  ·  ".join(
            str(part) for part in (
                event.get("pool_name", ""), event.get("item_type", ""), event.get("time", ""),
            ) if part
        )
        info.addWidget(Label(meta, "caption", self))
        row.addLayout(info, 1)

        result_text, result_tone = event_result(event)
        result_badge = Pill(result_text, result_tone, self)
        result_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row.addWidget(result_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(4)
        row.addWidget(self._interval(
            _tr("出金间隔", "5★ gap"),
            _tr("{n} 抽", "{n}").format(n=event.get("five_pity", UNKNOWN)), self._tone, self,
        ))
        up_pity = event.get("up_pity")
        row.addWidget(self._interval(
            _tr("UP 间隔", "UP gap"),
            UNKNOWN if up_pity is None else _tr("{n} 抽", "{n}").format(n=up_pity),
            "violet" if up_pity is not None else "neutral", self,
        ))
        outer.addLayout(row)
        five_pity = int(event.get("five_pity") or 0)
        # For UP-based limited pools the hard limit governs the UP interval,
        # not the gap between arbitrary five-stars. Keep the bar honest.
        if event.get("limited") and up_pity is not None:
            ratio = min(1.0, int(up_pity) / hard_pity) if hard_pity else 0.0
            bar_tooltip = _tr("UP 间隔：{n} 抽", "UP interval: {n} pulls").format(n=up_pity)
        else:
            ratio = min(1.0, five_pity / hard_pity) if hard_pity else 0.0
            bar_tooltip = _tr("本池出金间隔：{n} 抽", "5★ interval in this pool: {n} pulls").format(n=five_pity)
        self.interval_bar = GachaProgressBar(ratio, self._tone, 4, self)
        self.interval_bar.setToolTip(bar_tooltip)
        outer.addWidget(self.interval_bar)
        parts = [result_text, _tr("出金间隔 {n} 抽", "5★ interval: {n} pulls").format(n=five_pity)]
        if up_pity is not None:
            parts.append(_tr("UP 间隔 {n} 抽", "UP interval: {n} pulls").format(n=up_pity))
        self.setToolTip("  ·  ".join(parts))

    def _interval(self, caption: str, value: str, tone: str, parent) -> QWidget:
        box = QWidget(parent)
        # Let the non-wrapping caption/value report their real intrinsic width;
        # an earlier fixed minimum was narrower than the English captions.
        box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        value_label = GachaToneLabel(value, tone, 17, parent=box)
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        caption_label = Label(caption, "caption", box)
        caption_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(value_label)
        layout.addWidget(caption_label)
        return box

    def enterEvent(self, event):  # noqa: N802 - Qt override
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 - Qt override
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fill = QColor(theme.color("surface_alt") if self._hover else theme.color("surface"))
        painter.setPen(QPen(QColor(theme.color("border")), 0.9))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 13, 13)
        if self._hover:
            accent = tone_main(self._tone)
            accent.setAlphaF(0.75)
            painter.setPen(QPen(accent, 1.1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, 13, 13)
        painter.end()


class GachaEmptyState(QWidget):
    """An inviting empty state shown before any five-star is available."""

    def __init__(self, title: str, caption: str, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(128)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(4)
        layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(GachaIconTile("star", "neutral", 42, self), 0, Qt.AlignmentFlag.AlignHCenter)
        title_label = Label(title, "strong", self)
        title_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        caption_label = Label(caption, "caption", self)
        caption_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        caption_label.setWordWrap(True)
        layout.addWidget(title_label)
        layout.addWidget(caption_label)
        theme.changed.connect(self.update)

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        fill = QColor(theme.color("surface_alt"))
        border = QColor(theme.color("border_strong"))
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.15, Qt.PenStyle.DashLine))
        painter.drawRoundedRect(rect, 13, 13)
        painter.end()
