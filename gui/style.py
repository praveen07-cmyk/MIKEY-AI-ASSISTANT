"""gui/style.py — the Mark LVII look: type, colour mixing, shapes, button styles.

Everything visual that more than one panel needs lives here, so the HUD has
one voice instead of forty slightly different ones.

Type. No font files ship with the app, and none are downloaded: each role
names a list of families and Qt takes the first one the system has. Windows
has Bahnschrift, a DIN-style face that suits a HUD; macOS and Linux fall
through to their own sans. Numbers use a monospace so they do not jitter
while they change.

Colour. Stylesheets only ever use the palette's own hex values, because the
live re-theme (theme.retheme_all_widgets) works by replacing those exact
strings. Anything mixed or translucent is painted, and painting reads the
palette at paint time, so it re-themes for free.
"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF
from PyQt6.QtGui import QColor, QFont, QPolygonF

from gui.theme import C

DISPLAY_FAMILIES = ["Bahnschrift", "Segoe UI", "SF Pro Display", "Helvetica Neue",
                    "Noto Sans", "DejaVu Sans"]
MONO_FAMILIES = ["Cascadia Mono", "Consolas", "SF Mono", "Menlo", "DejaVu Sans Mono",
                 "Courier New"]
DISPLAY_CSS = ("'Bahnschrift', 'Segoe UI', 'SF Pro Display', 'Helvetica Neue', "
               "'Noto Sans', 'DejaVu Sans', sans-serif")
MONO_CSS = "'Cascadia Mono', 'Consolas', 'SF Mono', 'Menlo', 'DejaVu Sans Mono', monospace"


def _apply_weight(f: QFont, weight) -> None:
    if weight is None:
        return
    try:
        if int(getattr(weight, "value", weight)) < 0:
            return
    except (TypeError, ValueError):
        return
    f.setWeight(weight)


def hud_font(size: float, weight=None, italic: bool = False) -> QFont:
    """The display face at a point size — the drop-in for the old
    QFont("Courier New", size, weight). One point larger, because Courier
    New's letters are wide and light and the same size reads bigger."""
    f = QFont()
    f.setFamilies(DISPLAY_FAMILIES)
    f.setPointSizeF(float(size) + 1.0)
    _apply_weight(f, weight)
    f.setItalic(bool(italic))
    return f


def mono_font(size: float, weight=None) -> QFont:
    """A monospace at a point size, for keys, codes and columns of figures."""
    f = QFont()
    f.setFamilies(MONO_FAMILIES)
    f.setPointSizeF(float(size))
    _apply_weight(f, weight)
    return f


def px_font(px: float, weight=QFont.Weight.Normal, mono: bool = False,
            spacing: float = 0.0) -> QFont:
    """A face at a pixel size, for painted widgets that lay text out by pixel."""
    f = QFont()
    f.setFamilies(MONO_FAMILIES if mono else DISPLAY_FAMILIES)
    f.setPixelSize(max(1, int(px)))
    _apply_weight(f, weight)
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, float(spacing))
    return f


def blend(col, a: float, base=None) -> QColor:
    """`col` mixed onto the background (or `base`) by `a` — opaque, so it is
    drawn on the raster engine's fast path."""
    col, bg = QColor(col), QColor(base if base is not None else C.BG)
    k = max(0.0, min(1.0, float(a)))
    return QColor(int(bg.red() + (col.red() - bg.red()) * k),
                  int(bg.green() + (col.green() - bg.green()) * k),
                  int(bg.blue() + (col.blue() - bg.blue()) * k))


def with_alpha(col, a: float) -> QColor:
    c = QColor(col)
    c.setAlphaF(max(0.0, min(1.0, float(a))))
    return c


def chamfer(r: QRectF, cut: float, corners=("tl", "br")) -> QPolygonF:
    """A rectangle with the named corners cut at 45° — the HUD's panel shape."""
    x0, y0, x1, y1 = r.left(), r.top(), r.right(), r.bottom()
    pts = [QPointF(x0 + cut, y0)] if "tl" in corners else [QPointF(x0, y0)]
    pts += ([QPointF(x1 - cut, y0), QPointF(x1, y0 + cut)] if "tr" in corners
            else [QPointF(x1, y0)])
    pts += ([QPointF(x1, y1 - cut), QPointF(x1 - cut, y1)] if "br" in corners
            else [QPointF(x1, y1)])
    pts += ([QPointF(x0 + cut, y1), QPointF(x0, y1 - cut)] if "bl" in corners
            else [QPointF(x0, y1)])
    if "tl" in corners:
        pts.append(QPointF(x0, y0 + cut))
    return QPolygonF(pts)


def btn_css(kind: str = "dim", align: str = "left") -> str:
    """Unified Liquid Glass stylesheet for drawer/sidebar/panel buttons.

    Uses live `gui.theme.C` palette tokens only so `retheme_all_widgets` updates
    every button immediately without restarting.
    kind: "primary" (accent action), "dim" (standard glass item),
          "on" / "off" (toggle switch), "choice" (neutral selectable option).
    """
    pad = "padding: 0 12px;" if align == "left" else "padding: 0 8px;"
    base = f"text-align: {align}; {pad} border-radius: 10px; font-weight: 600;"
    if kind == "primary":
        return f"""
            QPushButton {{ background: {C.PRI_GHO}; color: {C.WHITE};
                border: 1px solid {C.PRI_DIM}; {base} }}
            QPushButton:hover {{ background: {C.PANEL2}; border: 1px solid {C.ACC}; color: {C.WHITE}; }}
            QPushButton:pressed {{ background: {C.DARK}; border: 1px solid {C.ACC}; }}
            QPushButton:disabled {{ color: {C.TEXT_DIM}; background: {C.DARK}; border: 1px solid {C.BORDER}; }}"""
    if kind == "on":
        return f"""
            QPushButton {{ background: {C.PRI_GHO}; color: {C.ACC};
                border: 1px solid {C.ACC}; border-left: 3px solid {C.ACC}; {base} }}
            QPushButton:hover {{ background: {C.PANEL2}; border-color: {C.ACC2}; color: {C.WHITE}; }}
            QPushButton:pressed {{ background: {C.DARK}; }}
            QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; }}"""
    if kind == "choice":
        return f"""
            QPushButton {{ background: {C.PANEL2}; color: {C.TEXT};
                border: 1px solid {C.BORDER_A}; {base} }}
            QPushButton:hover {{ background: {C.PRI_GHO}; color: {C.WHITE}; border: 1px solid {C.ACC}; }}
            QPushButton:pressed {{ background: {C.DARK}; border: 1px solid {C.PRI_DIM}; }}
            QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; }}"""
    # "dim" and "off" — unified dark translucent glass button
    return f"""
        QPushButton {{ background: {C.PANEL}; color: {C.TEXT if kind == 'dim' else C.TEXT_DIM};
            border: 1px solid {C.BORDER_A}; {base} }}
        QPushButton:hover {{ background: {C.PANEL2}; color: {C.WHITE}; border: 1px solid {C.ACC}; }}
        QPushButton:pressed {{ background: {C.DARK}; border: 1px solid {C.PRI_DIM}; }}
        QPushButton:disabled {{ color: {C.TEXT_DIM}; background: {C.DARK}; border: 1px solid {C.BORDER}; }}"""


def scroll_css() -> str:
    """Unified slim rounded Liquid Glass scrollbar driven by live `gui.theme.C`."""
    return f"""
        QScrollBar:vertical {{ background: transparent; width: 6px; border: none; margin: 4px 1px; }}
        QScrollBar::handle:vertical {{ background: {C.PRI_DIM}; border-radius: 3px; min-height: 28px; }}
        QScrollBar::handle:vertical:hover {{ background: {C.ACC}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; border: none; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        QScrollBar:horizontal {{ background: transparent; height: 6px; border: none; margin: 1px 4px; }}
        QScrollBar::handle:horizontal {{ background: {C.PRI_DIM}; border-radius: 3px; min-width: 28px; }}
        QScrollBar::handle:horizontal:hover {{ background: {C.ACC}; }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; border: none; }}
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}"""
