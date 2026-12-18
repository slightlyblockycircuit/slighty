"""gui/style.py — Slighty V0.2 Obsidian Prism glass typography, colour mixing & styles."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF
from PyQt6.QtGui import QColor, QFont, QPainterPath, QPolygonF

from gui.theme import C

DISPLAY_FAMILIES = ["Segoe UI Variable Text", "Segoe UI", "Inter", "SF Pro Text", "Helvetica Neue",
                    "Noto Sans", "DejaVu Sans"]
MONO_FAMILIES = ["Cascadia Code", "Cascadia Mono", "Consolas", "SF Mono", "Menlo", "DejaVu Sans Mono",
                 "Courier New"]
DISPLAY_CSS = ("'Segoe UI Variable Text', 'Segoe UI', 'Inter', 'SF Pro Text', 'Helvetica Neue', "
               "'Noto Sans', 'DejaVu Sans', sans-serif")
MONO_CSS = "'Cascadia Code', 'Cascadia Mono', 'Consolas', 'SF Mono', 'Menlo', monospace"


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
    """Smooth rounded-glass polygon helper (replaces legacy 45-degree HUD cuts)."""
    rad = max(4.0, min(14.0, float(cut) * 1.35))
    path = QPainterPath()
    path.addRoundedRect(r, rad, rad)
    return path.toFillPolygon()


def btn_css(kind: str = "dim", align: str = "left") -> str:
    """Obsidian Prism rounded glass button stylesheet."""
    pad = "padding: 0 13px;" if align == "left" else "padding: 0 10px;"
    base = f"text-align: {align}; {pad} border-radius: 10px;"
    if kind == "primary":
        return f"""
            QPushButton {{ background: {C.PRI_GHO}; color: {C.WHITE};
                border: 1px solid {C.PRI_DIM}; {base} }}
            QPushButton:hover {{ background: {C.PANEL2}; border-color: {C.PRI}; color: {C.WHITE}; }}
            QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; background: {C.PANEL}; }}"""
    if kind == "on":
        return f"""
            QPushButton {{ background: rgba(21, 128, 91, 0.24); color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; {base} }}
            QPushButton:hover {{ background: rgba(46, 230, 166, 0.26); border-color: {C.GREEN}; color: {C.WHITE}; }}
            QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; background: {C.PANEL}; }}"""
    if kind == "choice":
        return f"""
            QPushButton {{ background: {C.PANEL2}; color: {C.PRI};
                border: 1px solid {C.BORDER_A}; {base} }}
            QPushButton:hover {{ color: {C.WHITE}; border-color: {C.PRI}; }}"""
    # "dim" and "off"
    return f"""
        QPushButton {{ background: {C.PANEL}; color: {C.WHITE if kind == 'dim' else C.TEXT_DIM};
            border: 1px solid {C.BORDER}; {base} }}
        QPushButton:hover {{ background: {C.PANEL2}; color: {C.WHITE}; border-color: {C.BORDER_B}; }}
        QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; }}"""


def input_css(border: str | None = None, focus: str | None = None, bg: str | None = None, fg: str | None = None) -> str:
    return f"""
        QLineEdit {{
            background: {bg or C.DARK};
            color: {fg or C.WHITE};
            border: 1px solid {border or C.BORDER};
            border-radius: 10px;
            padding: 6px 12px;
            selection-background-color: {C.PRI_GHO};
        }}
        QLineEdit:focus {{ border: 1px solid {focus or C.PRI}; }}"""


def combo_css(border: str | None = None, bg: str | None = None, fg: str | None = None, sel_bg: str | None = None) -> str:
    return f"""
        QComboBox {{
            background: {bg or C.DARK};
            color: {fg or C.WHITE};
            border: 1px solid {border or C.BORDER};
            border-radius: 10px;
            padding: 5px 12px;
        }}
        QComboBox:hover {{ border-color: {C.BORDER_B}; }}
        QComboBox::drop-down {{ border: none; width: 22px; }}
        QComboBox QAbstractItemView {{
            background: {bg or C.PANEL};
            color: {fg or C.WHITE};
            border: 1px solid {C.BORDER_B};
            border-radius: 8px;
            selection-background-color: {sel_bg or C.PRI_GHO};
            padding: 4px;
        }}"""


def scroll_css() -> str:
    return f"""
        QScrollBar:vertical {{ background: transparent; width: 6px; border: none; margin: 2px 0; }}
        QScrollBar::handle:vertical {{ background: {C.BORDER_B}; border-radius: 3px; min-height: 22px; }}
        QScrollBar::handle:vertical:hover {{ background: {C.PRI_DIM}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; border: none; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        QScrollBar:horizontal {{ height: 0; }}"""
