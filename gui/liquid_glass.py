"""
gui/liquid_glass.py — Dynamic True Frosted Liquid Glass Design System.

Reads `gui.theme.C` LIVE on every paintEvent so selecting ANY color in
Customize Assistant (Sky Blue, Cyan, Crimson Red, Gold, Purple, Emerald Green,
Pure Black, Pure White, etc.) immediately updates the entire backdrop,
ambient radial light pools, translucent glass fills, specular highlights,
and refraction rim borders without restarting MIKEY.
"""

from __future__ import annotations

from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient,
)
from PyQt6.QtWidgets import (
    QFrame, QLabel, QLineEdit, QPushButton, QWidget,
)

from gui.style import blend, with_alpha
from gui.theme import C

GLASS_TOKENS: dict[str, object] = {
    "radius_sm": 8,
    "radius_md": 12,
    "radius_lg": 16,
    "radius_pill": 18,
    "pad_panel": 12,
    "gap_card": 10,
}


def qcol_safe(hex_str: str) -> QColor:
    c = QColor(hex_str)
    return c if c.isValid() else QColor("#0c2544")


def _alpha(hex_str: str, alpha_0_255: int) -> QColor:
    c = qcol_safe(hex_str)
    c.setAlpha(max(0, min(255, int(alpha_0_255))))
    return c


class LiquidGlassBackdrop(QWidget):
    """Root window backdrop reading `C.BG`, `C.DARK`, `C.PANEL`, `C.PRI`, and `C.ACC`
    LIVE so every theme color change transforms the ambient atmospheric pools instantly."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = float(self.width()), float(self.height())

        # Base deep gradient derived live from C.DARK / C.BG / C.PANEL
        bg = QLinearGradient(0, 0, W, H)
        bg.setColorAt(0.0, qcol_safe(C.DARK))
        bg.setColorAt(0.45, blend(C.PANEL, 0.45, C.BG))
        bg.setColorAt(1.0, qcol_safe(C.BG))
        p.fillRect(self.rect(), QBrush(bg))

        # Atmospheric radial light pools tinted live with C.ACC & C.PRI
        pools = (
            (W * 0.50, H * 0.44, max(W, H) * 0.46, _alpha(C.ACC, 58), _alpha(C.PRI, 0)),
            (W * 0.14, H * 0.22, max(W, H) * 0.34, _alpha(C.PRI_DIM, 52), _alpha(C.PRI, 0)),
            (W * 0.86, H * 0.72, max(W, H) * 0.36, _alpha(C.ACC, 42), _alpha(C.PRI, 0)),
            (W * 0.20, H * 0.86, max(W, H) * 0.28, _alpha(C.PRI, 32), _alpha(C.PRI, 0)),
        )
        for cx, cy, rad, c0, c1 in pools:
            rg = QRadialGradient(QPointF(cx, cy), rad)
            rg.setColorAt(0.0, c0)
            rg.setColorAt(1.0, c1)
            p.fillRect(self.rect(), QBrush(rg))

        # Delicate horizontal glass sheen lines tinted live from C.ACC2
        p.setPen(QPen(_alpha(C.ACC2, 12), 1.0))
        y = 48
        while y < H:
            p.drawLine(QLineF(0, y, W, y))
            y += 48
        p.end()


def paint_liquid_glass(
    p: QPainter,
    rect: QRectF,
    *,
    cut: float = 16.0,
    radius: float = 16.0,
    opaque: bool = False,
) -> QPainterPath:
    """
    Paint a true rounded frosted Liquid Glass surface using `gui.theme.C` LIVE:
    - Outer soft ambient glow halo
    - Translucent frosted fill (or 96% opaque for floating top-level WebGL overlays)
    - Curved top-half glass specular sheen
    - Directional refraction rim border derived from C.WHITE / C.ACC / C.PRI
    """
    r = min(float(radius), rect.width() * 0.25, rect.height() * 0.25)
    path = QPainterPath()
    path.addRoundedRect(rect, r, r)

    # 1. Soft floating ambient halo
    if opaque:
        p.setPen(QPen(QColor(0, 0, 0, 175), 5.5))
    else:
        p.setPen(QPen(_alpha(C.ACC, 26), 4.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)

    # 2. Frosted translucent glass fill derived from C.PANEL / C.PRI / C.DARK
    top_col = blend(C.PRI, 0.22, C.PANEL)
    mid_col = blend(C.PRI, 0.08, C.PANEL)
    bot_col = blend(C.DARK, 0.58, C.PANEL)
    fill_g = QLinearGradient(rect.left(), rect.top(), rect.right() * 0.4, rect.bottom())
    if opaque:
        fill_g.setColorAt(0.0, _alpha(top_col.name(), 246))
        fill_g.setColorAt(0.30, _alpha(qcol_safe(C.PANEL).name(), 246))
        fill_g.setColorAt(1.0, _alpha(bot_col.name(), 248))
    else:
        fill_g.setColorAt(0.0, _alpha(top_col.name(), 102))
        fill_g.setColorAt(0.28, _alpha(mid_col.name(), 118))
        fill_g.setColorAt(0.72, _alpha(qcol_safe(C.PANEL).name(), 134))
        fill_g.setColorAt(1.0, _alpha(bot_col.name(), 150))
    p.setBrush(QBrush(fill_g))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPath(path)

    # 3. Inner curved specular glass reflection clipped inside rounded path
    p.save()
    p.setClipPath(path)
    sheen = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.top() + rect.height() * 0.42)
    sheen.setColorAt(0.0, _alpha(C.WHITE, 34 if opaque else 50))
    sheen.setColorAt(0.42, _alpha(C.ACC2, 10 if opaque else 18))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(QRectF(rect.left(), rect.top(), rect.width(), rect.height() * 0.44), QBrush(sheen))

    diag = QLinearGradient(rect.left(), rect.top(), rect.left() + rect.width() * 0.65, rect.top() + rect.height() * 0.35)
    diag.setColorAt(0.0, _alpha(C.WHITE, 20))
    diag.setColorAt(0.5, _alpha(C.ACC2, 8))
    diag.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(rect, QBrush(diag))
    p.restore()

    # 4. Luminous directional refraction rim border derived from C.WHITE / C.ACC / C.PRI_DIM
    rim = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
    if opaque:
        rim.setColorAt(0.0, _alpha(C.WHITE, 215))
        rim.setColorAt(0.32, _alpha(C.ACC, 205))
        rim.setColorAt(0.75, _alpha(C.PRI_DIM, 138))
        rim.setColorAt(1.0, _alpha(C.PRI, 170))
    else:
        rim.setColorAt(0.0, _alpha(C.WHITE, 165))
        rim.setColorAt(0.28, _alpha(C.PRI, 128))
        rim.setColorAt(0.70, _alpha(C.PRI_DIM, 78))
        rim.setColorAt(1.0, _alpha(C.ACC2, 112))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QBrush(rim), 1.35 if opaque else 1.15))
    p.drawPath(path)

    # Extra bright short top-edge liquid glint
    glint = QLinearGradient(rect.left() + r, rect.top() + 0.8, rect.left() + rect.width() * 0.62, rect.top() + 0.8)
    glint.setColorAt(0.0, QColor(255, 255, 255, 0))
    glint.setColorAt(0.25, _alpha(C.WHITE, 170))
    glint.setColorAt(0.75, _alpha(C.ACC2, 92))
    glint.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setPen(QPen(QBrush(glint), 1.25))
    p.drawLine(QLineF(rect.left() + r, rect.top() + 0.9, rect.left() + rect.width() * 0.62, rect.top() + 0.9))

    return path


def glass_dialog_qss() -> str:
    """Unified rounded Liquid Glass stylesheet built live from `gui.theme.C`.

    Covers all core Qt widgets so dialogs, tool panels, and secondary screens
    share one consistent visual language and dynamically re-theme.
    """
    return f"""
        QDialog {{
            background: qlineargradient(x1:0, y1:0, x2:0.3, y2:1,
                stop:0 {C.PANEL2}, stop:0.28 {C.PANEL}, stop:1 {C.DARK});
            color: {C.TEXT};
            border: 1.5px solid {C.BORDER_B};
            border-radius: 14px;
        }}
        QLabel {{ color: {C.TEXT}; background: transparent; }}
        QGroupBox {{
            background: {C.PANEL};
            color: {C.ACC2};
            border: 1px solid {C.BORDER_A};
            border-radius: 12px;
            margin-top: 10px;
            padding: 12px 10px 10px 10px;
            font-weight: 600;
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            left: 12px;
            padding: 0 6px;
            color: {C.ACC};
        }}
        QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox,
        QListWidget, QTreeWidget, QTableWidget {{
            background: {C.DARK};
            color: {C.WHITE};
            border: 1px solid {C.BORDER_A};
            border-radius: 8px;
            padding: 6px 10px;
            selection-background-color: {C.PRI_GHO};
            selection-color: {C.WHITE};
        }}
        QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus,
        QComboBox:focus, QSpinBox:focus {{
            border: 1.2px solid {C.ACC};
            background: {C.PANEL};
        }}
        QComboBox::drop-down {{ border: none; width: 20px; }}
        QHeaderView::section {{
            background: {C.PANEL2};
            color: {C.TEXT};
            border: none;
            border-bottom: 1px solid {C.BORDER_A};
            padding: 6px 8px;
            font-weight: 600;
        }}
        QPushButton, QToolButton {{
            background: {C.PANEL};
            color: {C.TEXT};
            border: 1px solid {C.BORDER_A};
            border-radius: 10px;
            padding: 6px 14px;
            font-weight: 600;
        }}
        QPushButton:hover, QToolButton:hover {{
            background: {C.PANEL2};
            color: {C.WHITE};
            border: 1px solid {C.ACC};
        }}
        QPushButton:pressed, QToolButton:pressed {{
            background: {C.DARK};
            border: 1px solid {C.PRI_DIM};
        }}
        QPushButton:disabled, QToolButton:disabled {{
            color: {C.TEXT_DIM};
            background: {C.DARK};
            border: 1px solid {C.BORDER};
        }}
        QCheckBox, QRadioButton {{ color: {C.TEXT}; spacing: 8px; background: transparent; }}
        QCheckBox::indicator, QRadioButton::indicator {{
            width: 16px; height: 16px;
            border: 1px solid {C.BORDER_B};
            background: {C.DARK};
            border-radius: 4px;
        }}
        QRadioButton::indicator {{ border-radius: 8px; }}
        QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
            background: {C.ACC};
            border-color: {C.ACC};
        }}
        QProgressBar {{
            background: {C.DARK};
            color: {C.WHITE};
            border: 1px solid {C.BORDER_A};
            border-radius: 6px;
            text-align: center;
            height: 14px;
        }}
        QProgressBar::chunk {{ background: {C.ACC}; border-radius: 5px; }}
        QSlider::groove:horizontal {{
            background: {C.DARK};
            height: 6px;
            border-radius: 3px;
            border: 1px solid {C.BORDER};
        }}
        QSlider::sub-page:horizontal {{ background: {C.ACC}; border-radius: 3px; }}
        QSlider::handle:horizontal {{
            background: {C.WHITE};
            border: 1.5px solid {C.ACC};
            width: 14px;
            margin: -5px 0;
            border-radius: 7px;
        }}
        QTabWidget::pane {{
            border: 1px solid {C.BORDER_A};
            border-radius: 10px;
            background: {C.BG};
        }}
        QTabBar::tab {{
            background: {C.PANEL};
            color: {C.TEXT_MED};
            padding: 7px 14px;
            border: 1px solid {C.BORDER};
            border-top-left-radius: 8px;
            border-top-right-radius: 8px;
            margin-right: 3px;
        }}
        QTabBar::tab:selected {{
            background: {C.PRI_GHO};
            color: {C.WHITE};
            border-bottom: 2px solid {C.ACC};
        }}
        QScrollArea {{ background: transparent; border: none; }}
        QScrollArea > QWidget > QWidget {{ background: transparent; }}
        QScrollBar:vertical {{ background: transparent; width: 6px; border: none; margin: 4px 1px; }}
        QScrollBar::handle:vertical {{ background: {C.PRI_DIM}; border-radius: 3px; min-height: 28px; }}
        QScrollBar::handle:vertical:hover {{ background: {C.ACC}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; border: none; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        QScrollBar:horizontal {{ background: transparent; height: 6px; border: none; margin: 1px 4px; }}
        QScrollBar::handle:horizontal {{ background: {C.PRI_DIM}; border-radius: 3px; min-width: 28px; }}
        QScrollBar::handle:horizontal:hover {{ background: {C.ACC}; }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; border: none; }}
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
        QToolTip {{
            background: {C.PANEL2};
            color: {C.WHITE};
            border: 1px solid {C.ACC};
            border-radius: 6px;
            padding: 5px 8px;
        }}
    """


class GlassCard(QFrame):
    """Reusable rounded Liquid Glass card container."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setStyleSheet(
            f"GlassCard {{ background: {C.PANEL}; border: 1px solid {C.BORDER_A}; border-radius: 14px; }}"
        )


class GlassButton(QPushButton):
    """Reusable rounded Liquid Glass button with dynamic hover state."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            f"QPushButton {{ background: {C.PRI_GHO}; color: {C.TEXT}; "
            f"border: 1px solid {C.PRI_DIM}; border-radius: 10px; padding: 6px 14px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {C.PANEL2}; color: {C.WHITE}; border-color: {C.ACC}; }}"
        )


class GlassInput(QLineEdit):
    """Reusable rounded Liquid Glass text input."""

    def __init__(self, placeholder: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        if placeholder:
            self.setPlaceholderText(placeholder)
        self.setStyleSheet(
            f"QLineEdit {{ background: {C.DARK}; color: {C.WHITE}; "
            f"border: 1px solid {C.BORDER_A}; border-radius: 12px; padding: 6px 12px; }}"
            f"QLineEdit:focus {{ border: 1.2px solid {C.ACC}; }}"
        )


class GlassStatusIndicator(QLabel):
    """Reusable compact Liquid Glass status pill."""

    def __init__(self, text: str = "", color: str | None = None, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.set_status(text, color or C.ACC)

    def set_status(self, text: str, color: str | None = None) -> None:
        col = color or C.ACC
        self.setText(text)
        self.setStyleSheet(
            f"color: {col}; background: {C.PRI_GHO}; "
            f"border: 1px solid {col}; border-radius: 12px; padding: 3px 10px; font-weight: 600;"
        )
