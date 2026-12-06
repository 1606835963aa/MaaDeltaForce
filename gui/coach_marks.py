from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TransparentPushButton,
    isDarkTheme,
)

from gui.theme import ACCENT_COLOR


@dataclass
class CoachMarkStep:
    title: str
    description: str
    target_getter: Callable[[], QWidget | None]
    before_show: Callable[[], None] | None = None
    padding: int = 8
    radius: int = 10


class CoachMarksOverlay(QWidget):
    """
    Windows 11 Fluent 风格新手教学聚光灯引导浮层（Coach Marks）：
    - 全窗口半透明遮罩 + 目标控件圆角镂空聚光灯 + 翡翠绿高亮描边
    - 自动避障的气泡引导卡片（支持上/下/左/右自适应定位与小三角指示）
    - 支持上一步 / 下一步 / 跳过 / 键盘 Esc·←·→·Enter 及窗口尺寸实时跟随
    """

    finished = Signal(bool)  # True=completed, False=skipped

    def __init__(self, parent: QWidget, steps: list[CoachMarkStep]) -> None:
        super().__init__(parent)
        self._host = parent
        self._steps = list(steps)
        self._idx = 0
        self._spot_rect = QRect()
        self._spot_radius = 10
        self._card_placement = "bottom"  # bottom | top | right | left

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._build_card()
        self._host.installEventFilter(self)
        self.setGeometry(self._host.rect())

    def _build_card(self) -> None:
        self.card = QWidget(self)
        self.card.setObjectName("coachCard")
        self.card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.card.setFixedWidth(360)

        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)

        # Header: step pill + skip button
        top = QHBoxLayout()
        top.setSpacing(8)
        self.step_badge = QLabel("", self.card)
        self.step_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.btn_skip = TransparentPushButton("跳过引导", self.card)
        self.btn_skip.setFixedHeight(26)
        self.btn_skip.clicked.connect(lambda: self._finish(completed=False))
        top.addWidget(self.step_badge)
        top.addStretch(1)
        top.addWidget(self.btn_skip)
        lay.addLayout(top)

        self.title_lbl = StrongBodyLabel("", self.card)
        self.title_lbl.setStyleSheet("font-size: 15px; font-weight: 700;")
        self.title_lbl.setWordWrap(True)

        self.desc_lbl = BodyLabel("", self.card)
        self.desc_lbl.setWordWrap(True)

        lay.addWidget(self.title_lbl)
        lay.addWidget(self.desc_lbl)

        # Progress dots + navigation buttons
        bot = QHBoxLayout()
        bot.setContentsMargins(0, 4, 0, 0)
        bot.setSpacing(8)

        self.dots_lbl = CaptionLabel("", self.card)
        self.btn_prev = PushButton("上一步", self.card)
        self.btn_prev.setFixedHeight(30)
        self.btn_prev.clicked.connect(self._go_prev)

        self.btn_next = PrimaryPushButton("下一步", self.card)
        self.btn_next.setFixedHeight(30)
        self.btn_next.clicked.connect(self._go_next)

        bot.addWidget(self.dots_lbl)
        bot.addStretch(1)
        bot.addWidget(self.btn_prev)
        bot.addWidget(self.btn_next)
        lay.addLayout(bot)

        self._apply_card_theme()

    def _apply_card_theme(self) -> None:
        dark = isDarkTheme()
        bg = "#1D2430" if dark else "#FFFFFF"
        border = "rgba(0, 200, 150, 0.45)" if dark else "rgba(5, 150, 105, 0.35)"
        fg = "#F1F5F9" if dark else "#111827"
        muted = "#94A3B8" if dark else "#4B5563"
        self.card.setStyleSheet(
            f"#coachCard {{ background-color: {bg}; border: 1.5px solid {border}; border-radius: 12px; }}"
        )
        self.title_lbl.setStyleSheet(f"color: {fg}; font-size: 15px; font-weight: 700; background: transparent;")
        self.desc_lbl.setStyleSheet(f"color: {muted}; font-size: 13px; line-height: 1.5; background: transparent;")
        self.step_badge.setStyleSheet(
            "background-color: rgba(0, 200, 150, 0.16); color: #34D399; "
            "border: 1px solid rgba(0, 200, 150, 0.38); border-radius: 9px; "
            "padding: 2px 10px; font-size: 12px; font-weight: 600;"
        )
        self.dots_lbl.setStyleSheet("color: #34D399; font-size: 12px; letter-spacing: 2px; background: transparent;")

    def start(self) -> None:
        if not self._steps:
            self._finish(completed=True)
            return
        self._idx = 0
        self.setGeometry(self._host.rect())
        self.show()
        self.raise_()
        self.setFocus()
        self._show_step(0)

    def _show_step(self, idx: int) -> None:
        self._idx = max(0, min(idx, len(self._steps) - 1))
        step = self._steps[self._idx]
        if step.before_show is not None:
            try:
                step.before_show()
            except Exception:
                pass

        total = len(self._steps)
        self.step_badge.setText(f"新手引导 · {self._idx + 1} / {total}")
        self.title_lbl.setText(step.title)
        self.desc_lbl.setText(step.description)
        self.dots_lbl.setText("".join("●" if i == self._idx else "○" for i in range(total)))
        self.btn_prev.setVisible(self._idx > 0)
        self.btn_next.setText("开始使用" if self._idx == total - 1 else "下一步")

        self._apply_card_theme()
        self._reposition()

    def _compute_target_rect(self, step: CoachMarkStep) -> QRect:
        target = step.target_getter() if step.target_getter else None
        if target is None or not target.isVisible():
            return QRect()
        top_left = target.mapTo(self._host, QPoint(0, 0))
        rect = QRect(top_left, target.size())
        pad = step.padding
        return rect.adjusted(-pad, -pad, pad, pad).intersected(self.rect().adjusted(4, 4, -4, -4))

    def _reposition(self) -> None:
        self.setGeometry(self._host.rect())
        step = self._steps[self._idx]
        self._spot_radius = step.radius
        self._spot_rect = self._compute_target_rect(step)

        self.card.adjustSize()
        cw = self.card.width()
        ch = self.card.sizeHint().height()
        self.card.resize(cw, ch)

        w, h = self.width(), self.height()
        margin = 16
        gap = 16

        if self._spot_rect.isEmpty():
            self._card_placement = "center"
            self.card.move((w - cw) // 2, (h - ch) // 2)
            self.update()
            return

        sr = self._spot_rect
        space_below = h - sr.bottom() - margin
        space_above = sr.top() - margin
        space_right = w - sr.right() - margin
        space_left = sr.left() - margin

        # 优先下方 -> 上方 -> 右侧 -> 左侧
        if space_below >= ch + gap:
            self._card_placement = "bottom"
            x = max(margin, min(sr.center().x() - cw // 2, w - cw - margin))
            y = sr.bottom() + gap
        elif space_above >= ch + gap:
            self._card_placement = "top"
            x = max(margin, min(sr.center().x() - cw // 2, w - cw - margin))
            y = sr.top() - gap - ch
        elif space_right >= cw + gap:
            self._card_placement = "right"
            x = sr.right() + gap
            y = max(margin, min(sr.center().y() - ch // 2, h - ch - margin))
        elif space_left >= cw + gap:
            self._card_placement = "left"
            x = sr.left() - gap - cw
            y = max(margin, min(sr.center().y() - ch // 2, h - ch - margin))
        else:
            self._card_placement = "center"
            x = max(margin, (w - cw) // 2)
            y = max(margin, (h - ch) // 2)

        self.card.move(int(x), int(y))
        self.update()

    def _go_prev(self) -> None:
        if self._idx > 0:
            self._show_step(self._idx - 1)

    def _go_next(self) -> None:
        if self._idx + 1 < len(self._steps):
            self._show_step(self._idx + 1)
        else:
            self._finish(completed=True)

    def _finish(self, *, completed: bool) -> None:
        self._host.removeEventFilter(self)
        self.hide()
        self.finished.emit(completed)
        self.deleteLater()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._host and event.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show):
            self._reposition()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._finish(completed=False)
            return
        if key in (Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._go_next()
            return
        if key == Qt.Key.Key_Left:
            self._go_prev()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        # 吞掉背景遮罩点击，防止误触发底层按钮
        event.accept()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. 带聚光灯镂空的半透明暗色遮罩
        mask_path = QPainterPath()
        mask_path.setFillRule(Qt.FillRule.OddEvenFill)
        mask_path.addRect(QRectF(self.rect()))
        if not self._spot_rect.isEmpty():
            mask_path.addRoundedRect(QRectF(self._spot_rect), self._spot_radius, self._spot_radius)
        painter.fillPath(mask_path, QColor(8, 12, 18, 178))

        # 2. 目标区域柔和翡翠绿高亮光环与边框
        if not self._spot_rect.isEmpty():
            glow_pen = QPen(QColor(0, 200, 150, 75), 6.0)
            painter.setPen(glow_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(
                QRectF(self._spot_rect).adjusted(-1.5, -1.5, 1.5, 1.5),
                self._spot_radius + 1.5,
                self._spot_radius + 1.5,
            )

            ring_pen = QPen(QColor(ACCENT_COLOR), 2.0)
            painter.setPen(ring_pen)
            painter.drawRoundedRect(QRectF(self._spot_rect), self._spot_radius, self._spot_radius)

            # 3. 绘制气泡卡片指向聚光灯的小三角指示器
            cr = self.card.geometry()
            sr = self._spot_rect
            tri = QPolygonF()
            fill_col = QColor("#1D2430" if isDarkTheme() else "#FFFFFF")
            if self._card_placement == "bottom":
                ax = max(cr.left() + 24, min(sr.center().x(), cr.right() - 24))
                ay = cr.top()
                tri.append(QPoint(ax, ay - 9))
                tri.append(QPoint(ax - 9, ay + 1))
                tri.append(QPoint(ax + 9, ay + 1))
            elif self._card_placement == "top":
                ax = max(cr.left() + 24, min(sr.center().x(), cr.right() - 24))
                ay = cr.bottom()
                tri.append(QPoint(ax, ay + 9))
                tri.append(QPoint(ax - 9, ay - 1))
                tri.append(QPoint(ax + 9, ay - 1))
            elif self._card_placement == "right":
                ax = cr.left()
                ay = max(cr.top() + 24, min(sr.center().y(), cr.bottom() - 24))
                tri.append(QPoint(ax - 9, ay))
                tri.append(QPoint(ax + 1, ay - 9))
                tri.append(QPoint(ax + 1, ay + 9))
            elif self._card_placement == "left":
                ax = cr.right()
                ay = max(cr.top() + 24, min(sr.center().y(), cr.bottom() - 24))
                tri.append(QPoint(ax + 9, ay))
                tri.append(QPoint(ax - 1, ay - 9))
                tri.append(QPoint(ax - 1, ay + 9))

            if not tri.isEmpty():
                painter.setPen(QPen(QColor(0, 200, 150, 140), 1.2))
                painter.setBrush(fill_col)
                painter.drawPolygon(tri)

        painter.end()
