from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from qfluentwidgets import isDarkTheme


ACCENT_COLOR = "#00C896"  # Delta Force tactical emerald-teal

DEPT_COLORS = {
    "tech": "#38BDF8",     # Sky blue
    "work": "#F59E0B",     # Amber gold
    "medical": "#10B981",  # Emerald
    "armor": "#A78BFA",    # Violet
}

DEPT_SUBTITLES = {
    "tech": "枪械与配件",
    "work": "高穿透弹药",
    "medical": "药品与维修包",
    "armor": "头盔与护甲",
}


def build_app_icon(size: int = 64) -> QIcon:
    """绘制三角洲战术菱形徽标（支持任意 DPI，无外部图片依赖）。"""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#0F172A"))
    grad.setColorAt(1.0, QColor("#112A26"))

    margin = size * 0.06
    rect_size = size - margin * 2
    radius = size * 0.22
    painter.setBrush(grad)
    painter.setPen(QPen(QColor("#00C896"), max(1.5, size * 0.04)))
    painter.drawRoundedRect(margin, margin, rect_size, rect_size, radius, radius)

    # Tactical delta triangle
    cx = size * 0.5
    top = QPointF(cx, size * 0.20)
    bl = QPointF(size * 0.22, size * 0.74)
    br = QPointF(size * 0.78, size * 0.74)

    tri = QPainterPath()
    tri.moveTo(top)
    tri.lineTo(br)
    tri.lineTo(bl)
    tri.closeSubpath()

    tri_grad = QLinearGradient(top, br)
    tri_grad.setColorAt(0.0, QColor("#34D399"))
    tri_grad.setColorAt(1.0, QColor("#059669"))
    painter.setBrush(tri_grad)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawPath(tri)

    # Inner hollow cut for crisp tactical silhouette
    inner = QPainterPath()
    inner.moveTo(QPointF(cx, size * 0.39))
    inner.lineTo(QPointF(size * 0.61, size * 0.65))
    inner.lineTo(QPointF(size * 0.39, size * 0.65))
    inner.closeSubpath()
    painter.setBrush(QColor("#0F172A"))
    painter.drawPath(inner)

    painter.end()
    return QIcon(pixmap)


def badge_stylesheet(bg: str, fg: str, border: str = "transparent") -> str:
    return (
        f"background-color: {bg};"
        f"color: {fg};"
        f"border: 1px solid {border};"
        "border-radius: 10px;"
        "padding: 2px 10px;"
        "font-size: 12px;"
        "font-weight: 600;"
    )


def surface_palette() -> dict[str, str]:
    if isDarkTheme():
        return {
            "muted": "#9CA3AF",
            "subtle_bg": "rgba(255, 255, 255, 0.04)",
            "subtle_border": "rgba(255, 255, 255, 0.08)",
            "hero_start": "#112420",
            "hero_end": "#161B26",
            "log_bg": "#0D1117",
            "log_fg": "#E5E7EB",
            "warn_bg": "rgba(245, 158, 11, 0.14)",
            "warn_border": "rgba(245, 158, 11, 0.45)",
            "warn_fg": "#FCD34D",
        }
    return {
        "muted": "#6B7280",
        "subtle_bg": "rgba(0, 0, 0, 0.03)",
        "subtle_border": "rgba(0, 0, 0, 0.08)",
        "hero_start": "#ECFDF5",
        "hero_end": "#F0F9FF",
        "log_bg": "#111827",
        "log_fg": "#F3F4F6",
        "warn_bg": "rgba(245, 158, 11, 0.12)",
        "warn_border": "rgba(217, 119, 6, 0.40)",
        "warn_fg": "#B45309",
    }


def format_seconds(sec: int) -> str:
    sec = max(0, int(sec))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}"
