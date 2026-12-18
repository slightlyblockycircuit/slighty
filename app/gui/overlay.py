"""gui/overlay.py — JARVIS reactor-core desktop overlay.

A Rainmeter-style top-level overlay: frameless, translucent, always on top.
It owns its own window, so it stays on the desktop even when the old JARVIS
main window is hidden.

States
------
minimized  : 44 px core, no plate
hover      : 88 px core, quick settings on the left, system buttons on the right
expanded   : ~30 % of the screen wide, liquid-glass chat + input + bottom bar

The widget is intentionally self-contained and never raises into the audio
threads: feed it through the public methods, which are signal-backed.
"""
from __future__ import annotations

import html
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PyQt6.QtCore import (
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QEasingCurve,
    QPropertyAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QSizePolicy,
    QStackedWidget,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

try:
    from gui.theme import C, qcol
except Exception:
    class C:  # standalone fallback — the JARVIS palette
        BG, PANEL, PANEL2 = "#00060a", "#010d14", "#010f18"
        BORDER, BORDER_B, BORDER_A = "#0d3347", "#1a5c7a", "#0f4060"
        PRI, PRI_DIM, PRI_GHO = "#00d4ff", "#007a99", "#001f2e"
        ACC, ACC2, GREEN = "#ff6b00", "#ffcc00", "#00ff88"
        RED, MUTED_C = "#ff3355", "#ff3366"
        TEXT, TEXT_DIM, TEXT_MED = "#8ffcff", "#3a8a9a", "#5ab8cc"
        WHITE, DARK, BAR_BG = "#d8f8ff", "#000d14", "#011520"

    def qcol(hex_value: str, alpha: int = 255) -> QColor:
        c = QColor(hex_value)
        c.setAlpha(alpha)
        return c

try:
    from gui.reactor import Reactor3D
except Exception:
    Reactor3D = None

# ── Colours ────────────────────────────────────────────────────────────────
BG = qcol(C.BG)
PANEL = qcol(C.PANEL)
PANEL2 = qcol(C.PANEL2)
BORDER = qcol(C.BORDER)
BORDER_B = qcol(C.BORDER_B)
BORDER_A = qcol(C.BORDER_A)
PRI = qcol(C.PRI)
PRI_DIM = qcol(C.PRI_DIM)
PRI_GHO = qcol(C.PRI_GHO)
ACC = qcol(C.ACC)
ACC2 = qcol(C.ACC2)
GREEN = qcol(C.GREEN)
RED = qcol(C.RED)
MUTED_C = qcol(C.MUTED_C)
TEXT = qcol(C.TEXT)
TEXT_DIM = qcol(C.TEXT_DIM)
TEXT_MED = qcol(C.TEXT_MED)
WHITE = qcol(C.WHITE)
DARK = qcol(C.DARK)
BAR_BG = qcol(C.BAR_BG)

MINIMIZED_DIAMETER = 44
MINIMIZED_WINDOW = 112
HOVER_DIAMETER = 88
CONTROL_BAR_W = 226
CONTROL_BAR_H = 226
HOVER_W, HOVER_H = CONTROL_BAR_W, CONTROL_BAR_H
PANEL_W = 250
PANEL_GAP = 12
EXPANDED_STAGE = 92

BASE_DIR = Path(__file__).resolve().parent.parent
API_FILE = BASE_DIR / "config" / "api_keys.json"


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _lerp_color(a: QColor, b: QColor, t: float) -> QColor:
    t = _clamp(t, 0.0, 1.0)
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
        int(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


def _accent(level: float, width: float = 0.0) -> QColor:
    """JARVIS cyan → reactor orange → warning yellow as the voice gets louder."""
    level = _clamp(level, 0.0, 1.0)
    if level < 0.5:
        c = _lerp_color(PRI, ACC, level / 0.5)
    else:
        c = _lerp_color(ACC, ACC2, (level - 0.5) / 0.5)
    if width > 0.0:
        c = c.lighter(int(100 + 18 * width))
    return c


def load_saved_position() -> tuple[int, int] | None:
    try:
        cfg = json.loads(API_FILE.read_text(encoding="utf-8"))
        pos = cfg.get("reactor_core_pos")
        if isinstance(pos, dict) and "x" in pos and "y" in pos:
            return int(pos["x"]), int(pos["y"])
    except Exception:
        pass
    return None


def save_position(x: int, y: int) -> None:
    try:
        cfg: dict = {}
        if API_FILE.exists():
            try:
                cfg = json.loads(API_FILE.read_text(encoding="utf-8"))
            except Exception:
                cfg = {}
        cfg["reactor_core_pos"] = {"x": int(x), "y": int(y)}
        API_FILE.parent.mkdir(parents=True, exist_ok=True)
        API_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception:
        pass


def pythonw_path() -> str:
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.exists() else exe)


def create_windows_shortcut() -> tuple[bool, str]:
    """Make (or refresh) the SLIGHTY shortcut on the Desktop and Start Menu."""
    if os.name != "nt":
        return False, "Windows only."
    root = BASE_DIR
    launcher = root / "main.py"
    desktop = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop" / "SLIGHTY.lnk"
    start = (
        Path(os.environ.get("APPDATA", str(Path.home())))
        / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "SLIGHTY.lnk"
    )
    script = f"""$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
foreach ($path in @('{desktop}', '{start}')) {{
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = '{pythonw_path()}'
    $s.Arguments = '"{launcher}"'
    $s.WorkingDirectory = '{root}'
    $s.WindowStyle = 1
    $s.Description = 'SLIGHTY desktop assistant'
    $s.Save()
}}
"""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(script)
            tmp = fh.name
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", tmp],
            capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        Path(tmp).unlink(missing_ok=True)
        return True, "Shortcuts created."
    except Exception as exc:  # noqa: BLE001 - reported to the user
        return False, f"Could not create shortcut: {exc}"


# ── Small painted buttons ──────────────────────────────────────────────────
class UtilityShell(QWidget):
    """One frameless settings shell: menu page or its child page fills the same area."""

    child_closed = pyqtSignal(object)

    _OW, _OH = 440, 560

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("SLIGHTY")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self._previous: QWidget | None = None
        self._current: QWidget | None = None
        self.stack = QStackedWidget(self)
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.stack)
        self.setFixedSize(self._OW, self._OH)
        self.hide()

    def _keep_on_screen(self, centre_before: QRect | None = None) -> None:
        """Frameless tool: after a resize the window must still fit, or half
        of a settings page lands outside the desktop where nobody can reach
        it. Centre on where the page used to be, then slide inside the screen."""
        scr = self.screen()
        if scr is None:
            scr = QApplication.primaryScreen()
        if scr is None:
            return
        g = scr.availableGeometry()
        margin = 8
        if centre_before is not None:
            self.move(centre_before.center().x() - self.width() // 2,
                      centre_before.center().y() - self.height() // 2)
        x = int(_clamp(self.x(), g.left() + margin, g.right() - self.width() - margin))
        y = int(_clamp(self.y(), g.top() + margin, g.bottom() - self.height() - margin))
        if x != self.x() or y != self.y():
            self.move(x, y)

    def show_page(self, page: QWidget, width: int | None = None, height: int | None = None) -> None:
        if page is None:
            return
        self._previous = self._current
        self._current = page
        # A child hides itself when CANCEL/SAVE/back is pressed. Tell the
        # overlay so the parent settings shell goes away with it.
        if page not in getattr(self, "_menu_pages", ()):
            page.installEventFilter(self)
        if page.parent() is not self:
            page.setParent(self)
        if self.stack.indexOf(page) < 0:
            self.stack.addWidget(page)
        before = self.frameGeometry() if self.isVisible() else None
        width = int(width or page.sizeHint().width() or self._OW)
        height = int(height or page.sizeHint().height() or self._OH)
        width = max(360, width)
        height = max(420, height)
        self.setFixedSize(width, height)
        self.stack.setCurrentWidget(page)
        if not self.isVisible():
            scr = QApplication.primaryScreen().availableGeometry()
            if self.x() <= scr.left() and self.y() <= scr.top():
                self.move(
                    scr.center().x() - width // 2,
                    scr.center().y() - height // 2,
                )
            else:
                self.move(max(scr.left() + 8, min(self.x(), scr.right() - width - 8)),
                          max(scr.top() + 8, min(self.y(), scr.bottom() - height - 8)))
        self._keep_on_screen(before)
        page.show()
        self.show()
        self.raise_()
        self._keep_on_screen(before)

    def return_to_menu(self, menu: QWidget) -> None:
        if menu is None:
            return
        if self.stack.indexOf(menu) < 0:
            self.stack.addWidget(menu)
        self._current = menu
        self.setFixedSize(menu.width(), menu.height())
        self.stack.setCurrentWidget(menu)
        menu.show()
        self._keep_on_screen()

    def close_current(self) -> QWidget | None:
        """Close the child page and leave the menu underneath."""
        current = self.stack.currentWidget()
        menu = self._previous
        if menu is None and current is not None:
            idx = self.stack.indexOf(current)
            menu = self.stack.widget(0 if idx != 0 else 1)
        if current is not None:
            current.hide()
        if menu is not None:
            self._current = menu
            self.stack.setCurrentWidget(menu)
            menu.show()
            self.setFixedSize(menu.width(), menu.height())
        return menu

    def eventFilter(self, obj, event) -> bool:
        if (event.type() == QEvent.Type.Hide and not getattr(self, "_closing", False)
                and obj is self._current
                and obj is self.stack.currentWidget()
                and obj not in getattr(self, "_menu_pages", ())):
            self.child_closed.emit(obj)
        return super().eventFilter(obj, event)


class CoreButton(QWidget):
    """A 30 px circular button, painted to match the core."""

    clicked = pyqtSignal()
    hover_changed = pyqtSignal(bool)

    def __init__(self, kind: str, parent: QWidget | None = None,
                 diameter: int = 30) -> None:
        super().__init__(parent)
        self._kind = kind
        self._diameter = diameter
        self._hover = False
        self._pressed = False
        self._muted = False
        self._count = 3          # for the interrupt button (||| -> square)
        self.setFixedSize(diameter, diameter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip({
            "mic": "Mute / unmute microphone",
            "stop": "Interrupt SLIGHTY",
            "sliders": "Controls — the everyday switches",
            "gear": "Setup — things you set once",
            "close": "Collapse / hide to the tray",
            "power": "Quit SLIGHTY",
        }.get(kind, ""))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    # -- public ------------------------------------------------------------
    def set_kind(self, kind: str) -> None:
        self._kind = kind
        self.update()

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self.update()

    # -- events ------------------------------------------------------------
    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._hover = True
        self.hover_changed.emit(True)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self._pressed = False
        self.hover_changed.emit(False)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        was = self._pressed
        self._pressed = False
        self.update()
        if was and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    # -- paint -------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        d = self._diameter
        c = d / 2.0
        accent = _accent(0.35 if self._hover else 0.15)

        # glow
        grad = QRadialGradient(QPointF(c, c), c)
        glow = QColor(accent)
        glow.setAlpha(90 if self._hover else 45)
        grad.setColorAt(0.0, glow)
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(c, c), c, c)

        # body
        p.setBrush(QColor(1, 13, 20, 225 if self._pressed else 195))
        pen = QPen(QColor(accent))
        pen.setWidthF(1.2)
        p.setPen(pen)
        rr = c - 1.5
        p.drawEllipse(QPointF(c, c), rr, rr)

        # glyph
        gpen = QPen(QColor(216, 248, 255, 245 if self._hover else 215))
        gpen.setWidthF(1.7)
        gpen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(gpen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        k = self._kind
        if k == "mic":
            p.drawRoundedRect(QRectF(c - 3, c - 8, 6, 10), 3, 3)
            p.drawArc(QRectF(c - 6, c - 5, 12, 11), 200 * 16, 140 * 16)
            p.drawLine(QPointF(c, c + 6), QPointF(c, c + 9))
            p.drawLine(QPointF(c - 3.5, c + 9), QPointF(c + 3.5, c + 9))
            if self._muted:
                p.setPen(QPen(MUTED_C, 1.8))
                p.drawLine(QPointF(c - 8, c - 8), QPointF(c + 8, c + 8))
        elif k == "stop":
            p.setBrush(QColor(216, 248, 255, 235 if self._hover else 205))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(c - 4.5, c - 4.5, 9, 9), 1.6, 1.6)
        elif k == "sliders":
            for y_i, offset in ((-5, 0), (0, 1), (5, -1)):
                p.drawLine(QPointF(c - 7, c + y_i), QPointF(c + 7, c + y_i))
                p.drawEllipse(QPointF(c + offset, c + y_i), 1.8, 1.8)
        elif k == "gear":
            p.drawEllipse(QPointF(c, c), 3.0, 3.0)
            for i in range(8):
                a = math.radians(i * 45)
                p.drawLine(
                    QPointF(c + math.cos(a) * 5.0, c + math.sin(a) * 5.0),
                    QPointF(c + math.cos(a) * 7.0, c + math.sin(a) * 7.0),
                )
        elif k == "close":
            p.drawLine(QPointF(c - 5, c - 5), QPointF(c + 5, c + 5))
            p.drawLine(QPointF(c + 5, c - 5), QPointF(c - 5, c + 5))
        elif k == "power":
            p.drawArc(QRectF(c - 6, c - 6, 12, 12), 120 * 16, 300 * 16)
            p.drawLine(QPointF(c, c - 8), QPointF(c, c - 1))
        p.end()


# ── Overlay window ─────────────────────────────────────────────────────────
class OverlayWindow(QWidget):
    text_submitted = pyqtSignal(str)
    mute_toggled = pyqtSignal(bool)
    interrupt_requested = pyqtSignal()
    file_dropped = pyqtSignal(str)
    quit_requested = pyqtSignal()      # Ctrl+Shift+right-click on the core

    # thread-safe inlets
    level_in = pyqtSignal(float)
    visemes_in = pyqtSignal(object, float, float)
    state_in = pyqtSignal(str)
    chat_in = pyqtSignal(str, str, bool)
    log_in = pyqtSignal(str)
    swarm_in = pyqtSignal(object)
    update_in = pyqtSignal(object)

    def __init__(self, parent: QWidget | None = None, engine=None) -> None:
        super().__init__(parent)

        self.setWindowTitle("SLIGHTY")  # updated from configured identity below
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)

        # state
        self._state = "minimized"
        self._always_on_top = True
        self._muted = False
        self._status = "LISTENING"
        self._speaking = False
        self._thinking = False
        self._level = 0.0
        self._level_target = 0.0
        self._openness = 0.0
        self._width = 0.0
        self._breath = 0.0
        self._spin = 0.0
        self._pulse = 0.0
        self._pulse_active = False
        self._hover_check = 0.0
        # The hover-leave timers read this before any drawer has ever been
        # shown; without a default they raise on the first mouse-out.
        self._drawer_host_hover = False
        self._assistant_label = "SLIGHTY"
        self._last_tick = time.monotonic()
        self._reactor3d = Reactor3D() if Reactor3D is not None else None
        self._diameter = float(MINIMIZED_DIAMETER)
        self._exp_t = 0.0
        self._drop_active = False
        self._expanded_w = 560
        self._expanded_h = 560
        self._hover_h = HOVER_H
        self._engine = engine
        self._anim = None
        self._animating = False
        self._anim_target = None
        self._click_through = False
        # Activity indicators shown as three dots in the floating panel:
        # mic (green), camera (cyan), screen-watch (amber). Kept here because
        # the main HUD is normally hidden — this is the surface people see.
        self._cam_active = False
        self._screen_active = False
        self._voice_lock_active = False
        self._active_tab = "chat"  # 'chat' | 'swarm'
        self._swarm_active_count = 0
        try:
            from memory.config_manager import get_overlay_opacity
            self._menu_opacity = get_overlay_opacity()
        except Exception:
            self._menu_opacity = 0.5

        # position: _rest is the top-left of the 44px core
        saved = load_saved_position()
        if saved is None:
            saved = self._auto_place()
        self._rest = QPoint(*saved)
        self._clamp_rest()

        # drag
        self._press_global: QPoint | None = None
        self._win_origin = QPoint()
        self._moved = False
        self._dragging = False
        self._drag_core: QPointF | None = None

        # hover timers
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(110)
        self._hover_timer.timeout.connect(self._enter_hover)
        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(160)
        self._leave_timer.timeout.connect(self._maybe_leave_hover)

        # viseme schedule
        self._vis_frames: list[tuple[float, float, float]] = []
        self._vis_hop = 0.02
        self._vis_at = 0.0
        self._vis_taken = True

        # chat
        self._messages: list[dict] = []
        self._stream_role: str | None = None
        self._speak_t0 = time.time()
        self._last_highlight = -1
        self._chat_dirty = True

        # children
        self._chat = QTextBrowser(self)
        self._chat.setFrameShape(QTextBrowser.Shape.NoFrame)
        self._chat.setStyleSheet(
            """
            QTextBrowser {
                background: transparent; border: none; padding: 0px;
                color: #8ffcff; font-family: 'Segoe UI'; font-size: 13px;
                selection-background-color: rgba(0,212,255,80);
            }
            QScrollBar:vertical { background: transparent; width: 6px; margin: 0; }
            QScrollBar::handle:vertical {
                background: rgba(0,212,255,80); border-radius: 3px; min-height: 24px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px; background: transparent;
            }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                background: transparent;
            }
            """
        )
        self._chat.setHtml("")

        # Slighty V0.1.7: live parallel sub-agents tab + pill switcher
        try:
            from gui.swarm_panel import SwarmPanel
            self._swarm_panel = SwarmPanel(self)
            self._swarm_panel.view_task.connect(self._on_swarm_view_task)
            self._swarm_panel.hide()
        except Exception:
            self._swarm_panel = None

        self._tab_chat_btn = QPushButton("CHAT", self)
        self._tab_swarm_btn = QPushButton("SWARM (0)", self)
        for tb, tname in ((self._tab_chat_btn, "chat"), (self._tab_swarm_btn, "swarm")):
            tb.setCursor(Qt.CursorShape.PointingHandCursor)
            tb.setFixedHeight(22)
            tb.clicked.connect(lambda _=False, n=tname: self._set_tab(n))
            tb.hide()
        self._update_tab_styles()

        self._pending_update = None
        self._update_banner = QPushButton("⬆ Newer version detected — click this to update", self)
        self._update_banner.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_banner.setFixedHeight(24)
        self._update_banner.setStyleSheet("""
            QPushButton {
                background: rgba(0, 230, 140, 32);
                color: #8cffc8;
                border: 1px solid rgba(0, 230, 140, 140);
                border-radius: 11px;
                font-family: 'Segoe UI'; font-size: 10px; font-weight: bold;
                letter-spacing: 0.6px; padding: 0 10px;
            }
            QPushButton:hover {
                background: rgba(0, 230, 140, 62);
                color: #ffffff;
                border: 1px solid #00ff99;
            }
        """)
        self._update_banner.clicked.connect(self._on_update_banner_clicked)
        self._update_banner.hide()

        self._update_toast = QPushButton("⬆ Newer version detected — click this to update")
        self._update_toast.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self._update_toast.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._update_toast.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_toast.setStyleSheet("""
            QPushButton {
                background: rgba(8, 22, 34, 235);
                color: #8cffc8;
                border: 1px solid rgba(0, 230, 140, 185);
                border-radius: 13px;
                font-family: 'Segoe UI'; font-size: 10px; font-weight: bold;
                letter-spacing: 0.4px; padding: 5px 12px;
            }
            QPushButton:hover {
                background: rgba(12, 40, 52, 245);
                color: #ffffff;
                border: 1px solid #00ff99;
            }
        """)
        self._update_toast.clicked.connect(self._on_update_banner_clicked)
        self._update_toast.hide()

        self._input = QLineEdit(self)
        self._input.setPlaceholderText("Ask SLIGHTY…")  # updated from configured identity
        self._input.setStyleSheet(
            """
            QLineEdit {
                background: rgba(0,212,255,12);
                border: 1px solid rgba(0,212,255,75);
                border-radius: 17px; padding: 6px 14px;
                color: #d8f8ff; font-family: 'Segoe UI'; font-size: 12px;
                selection-background-color: rgba(0,212,255,90);
            }
            QLineEdit:focus { border: 1px solid rgba(0,212,255,160); }
            """
        )
        self._input.returnPressed.connect(self._submit_input)

        def btn(kind: str) -> CoreButton:
            b = CoreButton(kind, self)
            b.clicked.connect(lambda k=kind: self._button(k))
            return b

        # Hover controls live in a separate, always-on-top popup. The reactor
        # window itself never resizes while hovering, which eliminates the
        # enter/leave/resize feedback loop that made the whole widget shake.
        self._controls_popup = QWidget(None)
        self._controls_popup.setWindowTitle("")
        self._controls_popup.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self._controls_popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._controls_popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._controls_popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self._controls_popup.setFixedSize(CONTROL_BAR_W, CONTROL_BAR_H)
        self._controls_popup.setMouseTracking(True)
        self._controls_popup.hide()
        self._controls_popup.installEventFilter(self)
        self._controls_hover = False

        def popup_button(kind: str, x: int, y: int) -> CoreButton:
            b = CoreButton(kind, self._controls_popup, diameter=34)
            b.move(x, y)
            b.clicked.connect(lambda k=kind: self._button(k))
            b.show()
            return b

        self._quick_mic = popup_button("mic", 52, 52)
        self._quick_stop = popup_button("stop", 140, 52)
        self._quick_sliders = popup_button("sliders", 52, 140)
        self._quick_gear = popup_button("gear", 140, 140)
        self._hover_buttons = [self._quick_mic, self._quick_stop,
                               self._quick_sliders, self._quick_gear]
        self._hover_captions: list[tuple[str, QRectF]] = []

        # expanded bottom bar
        self._bar_mic = btn("mic")
        self._bar_stop = btn("stop")
        self._bar_sliders = btn("sliders")
        self._bar_gear = btn("gear")
        self._bar_power = btn("power")
        self._bar_power.setToolTip("Shut SLIGHTY down completely")
        # No X button: the ⏻ power button is the rightmost control.
        self._bar_buttons = [self._bar_mic, self._bar_stop,
                             self._bar_sliders, self._bar_gear,
                             self._bar_power]

        for b in self._bar_buttons:
            b.hide()

        # One persistent settings shell. The parent page and the child page
        # use the same widget stack and geometry, so the controls always appear
        # where the original menu was.
        self._drawer_host = UtilityShell()
        self._drawer_host.setFixedSize(440, 508)
        self._drawer_host.installEventFilter(self)
        self._panel_hover = {"gear": False, "sliders": False}
        self._icon_hover = {"gear": False, "sliders": False}
        self._setup_panel = None
        self._controls_panel = None
        self._return_panel = None
        try:
            if self._engine is not None:
                self._setup_panel = self._engine._build_quick_drawer(parent=self._drawer_host)
                self._controls_panel = self._engine._build_controls_drawer(parent=self._drawer_host)
                for panel in (self._setup_panel, self._controls_panel):
                    if panel is not None:
                        panel.setFixedWidth(440)
                        panel.setFixedHeight(508)
                        panel.installEventFilter(self)
        except Exception:
            self._setup_panel = None
            self._controls_panel = None

        self._drawer_host._menu_pages = tuple(
            p for p in (self._setup_panel, self._controls_panel) if p is not None)
        self._drawer_host.child_closed.connect(self._on_utility_child_closed)

        if self._engine is not None:
            self._engine._overlay_utility_host = self._drawer_host
            self._engine._overlay_drawers = []

        self._quick_gear.hover_changed.connect(
            lambda hovered: self._on_utility_hover("gear", hovered))
        self._quick_sliders.hover_changed.connect(
            lambda hovered: self._on_utility_hover("sliders", hovered))

        # signals (queued so worker threads are safe)
        self.level_in.connect(self._apply_level, Qt.ConnectionType.QueuedConnection)
        self.visemes_in.connect(self._apply_visemes, Qt.ConnectionType.QueuedConnection)
        self.state_in.connect(self._apply_state, Qt.ConnectionType.QueuedConnection)
        self.chat_in.connect(self._apply_chat, Qt.ConnectionType.QueuedConnection)
        self.log_in.connect(self._apply_log, Qt.ConnectionType.QueuedConnection)
        self.swarm_in.connect(self._apply_swarm, Qt.ConnectionType.QueuedConnection)
        self.update_in.connect(self._apply_update_info, Qt.ConnectionType.QueuedConnection)

        # Embedded settings pages hide themselves without knowing about the
        # shared host they live in. Watch for an empty one instead of leaving
        # an invisible, mouse-blocking window behind.
        self._host_watch = QTimer(self)
        self._host_watch.setInterval(250)
        self._host_watch.timeout.connect(self._watch_utility_host)
        self._host_watch.start()

        # animation tick
        self._tick = QTimer(self)
        self._tick.setInterval(16)
        self._tick.timeout.connect(self._on_tick)
        self._tick.start()

        self._apply_geometry()
        self._layout_children()

    # ── public API (thread-safe) ──────────────────────────────────────────
    @property
    def always_on_top(self) -> bool:
        return self._always_on_top

    @property
    def muted(self) -> bool:
        return self._muted

    def set_audio_level(self, level: float) -> None:
        self.level_in.emit(float(level))

    def update_visualization(self, level: float, openness: float, width: float) -> None:
        self.visemes_in.emit((float(level), float(openness), float(width)), 0.02, time.time())

    def push_visemes(self, frames, hop: float, at: float) -> None:
        try:
            frames = list(frames or [])
        except Exception:
            frames = []
        if frames:
            self.visemes_in.emit(frames, float(hop or 0.02), float(at or time.time()))

    def set_state(self, state: str) -> None:
        self.state_in.emit(str(state or ""))

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        for b in (self._quick_mic, self._bar_mic):
            b.set_muted(self._muted)
        self.update()

    def set_identity(self, name: str) -> None:
        """Rename the assistant everywhere the overlay exposes it."""
        display = str(name or "").strip().upper() or "SLIGHTY"
        self._assistant_label = display
        self.setWindowTitle(display)
        self._input.setPlaceholderText(f"Ask {display}…")
        self._chat_dirty = True
        self.apply_theme()
        self._refresh_chat(force=True)
        self.update()

    def apply_theme(self) -> None:
        """Reload the palette after apply_ui_accent re-derives C."""
        global BG, PANEL, PANEL2, BORDER, BORDER_B, BORDER_A
        global PRI, PRI_DIM, PRI_GHO, ACC, ACC2, GREEN, RED, MUTED_C
        global TEXT, TEXT_DIM, TEXT_MED, WHITE, DARK, BAR_BG
        BG = qcol(C.BG)
        PANEL = qcol(C.PANEL)
        PANEL2 = qcol(C.PANEL2)
        BORDER = qcol(C.BORDER)
        BORDER_B = qcol(C.BORDER_B)
        BORDER_A = qcol(C.BORDER_A)
        PRI = qcol(C.PRI)
        PRI_DIM = qcol(C.PRI_DIM)
        PRI_GHO = qcol(C.PRI_GHO)
        ACC = qcol(C.ACC)
        ACC2 = qcol(C.ACC2)
        GREEN = qcol(C.GREEN)
        RED = qcol(C.RED)
        MUTED_C = qcol(C.MUTED_C)
        TEXT = qcol(C.TEXT)
        TEXT_DIM = qcol(C.TEXT_DIM)
        TEXT_MED = qcol(C.TEXT_MED)
        WHITE = qcol(C.WHITE)
        DARK = qcol(C.DARK)
        BAR_BG = qcol(C.BAR_BG)

        def rgb(qcolor: QColor) -> str:
            return f"{qcolor.red()}, {qcolor.green()}, {qcolor.blue()}"

        self._chat.setStyleSheet(f"""
            QTextBrowser {{
                background: transparent; border: none; padding: 0px;
                color: #{C.TEXT.lstrip('#')}; font-family: 'Segoe UI'; font-size: 13px;
                selection-background-color: rgba({rgb(PRI)}, 0.35);
            }}
            QScrollBar:vertical {{ background: transparent; width: 6px; margin: 0; }}
            QScrollBar::handle:vertical {{ background: rgba({rgb(PRI)}, 0.32);
                border-radius: 3px; min-height: 24px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px; background: transparent; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent; }}
        """)
        self._input.setStyleSheet(f"""
            QLineEdit {{
                background: rgba({rgb(PRI)}, 0.07);
                border: 1px solid rgba({rgb(PRI)}, 0.30);
                border-radius: 17px; padding: 6px 14px;
                color: #{C.WHITE.lstrip('#')}; font-family: 'Segoe UI'; font-size: 12px;
                selection-background-color: rgba({rgb(PRI)}, 0.38);
            }}
            QLineEdit:focus {{ border: 1px solid rgba({rgb(PRI)}, 0.58); }}
        """)
        self.update()

    def stream_chat(self, role: str, text: str, final: bool = False) -> None:
        self.chat_in.emit(str(role or "assistant"), str(text or ""), bool(final))

    def write_log(self, text: str) -> None:
        self.log_in.emit(str(text or ""))

    def clear_chat(self) -> None:
        self._messages = []
        self._stream_role = None
        self._refresh_chat(force=True)

    def set_always_on_top(self, on: bool) -> None:
        self._always_on_top = bool(on)
        flags = self.windowFlags()
        if on:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        else:
            flags &= ~Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self._apply_geometry()
        self.show()

    # ── placement ─────────────────────────────────────────────────────────
    def _screen_rect(self):
        scr = self.screen() or QApplication.primaryScreen()
        return scr.availableGeometry()

    def _auto_place(self) -> tuple[int, int]:
        """bottom-right → bottom-left → mid-left → bottom-centre."""
        g = QApplication.primaryScreen().availableGeometry()
        m = 24
        d = MINIMIZED_DIAMETER
        cands = [
            (g.right() - d - m, g.bottom() - d - m),      # right
            (g.left() + m, g.bottom() - d - m),           # left
            (g.left() + m, g.center().y() - d // 2),      # west
            (g.center().x() - d // 2, g.bottom() - d - m),  # south
        ]
        for x, y in cands:
            if g.contains(QRect(x, y, d, d)):
                return x, y
        return g.left() + m, g.bottom() - d - m

    def _clamp_rest(self) -> None:
        g = self._screen_rect()
        # Clamp around the CORE CENTRE for the largest window the core ever
        # grows to (the hover circle), not the 44px dot. The old clamp used
        # 44px and let the 112px hover window hang off the right/bottom edge.
        half = MINIMIZED_WINDOW // 2
        c = MINIMIZED_DIAMETER // 2
        self._rest.setX(int(_clamp(self._rest.x() + c,
                                   g.left() + half, g.right() - half) - c))
        self._rest.setY(int(_clamp(self._rest.y() + c,
                                   g.top() + half, g.bottom() - half) - c))

    def _target_rect(self, state: str) -> QRect:
        g = self._screen_rect()
        if state == "expanded":
            self._expanded_w = int(_clamp(g.width() * 0.30, 430, 600))
            self._expanded_h = int(_clamp(g.height() * 0.44, 390, 560))
            w, h = self._expanded_w, self._expanded_h
            cx = self._rest.x() + MINIMIZED_DIAMETER // 2
            cy = self._rest.y() + MINIMIZED_DIAMETER // 2
            screen_cx = (g.left() + g.right()) / 2
            screen_cy = (g.top() + g.bottom()) / 2
            dx = screen_cx - cx
            dy = screen_cy - cy

            if abs(dx) < 120 and abs(dy) < 120:
                # Near the exact centre, open the chat on the screen's centre
                # so it reads as a modal page instead of an anchored panel.
                x = int(_clamp(screen_cx - w / 2, g.left() + 8, g.right() - w - 8))
                y = int(_clamp(screen_cy - h / 2, g.top() + 8, g.bottom() - h - 8))
            elif abs(dx) >= abs(dy) * 1.25:
                # The core is horizontally displaced; expand horizontally toward
                # the usable centre instead of teleporting the panel below it.
                x = (cx + 20 if dx > 0 else cx - w - 20)
                x = int(_clamp(x, g.left() + 8, g.right() - w - 8))
                y = int(_clamp(cy - h / 2, g.top() + 8, g.bottom() - h - 8))
            elif abs(dy) >= abs(dx) * 1.25:
                # The core is vertically displaced; expand toward the free half
                # and keep the chat centred horizontally.
                x = int(_clamp(cx - w / 2, g.left() + 8, g.right() - w - 8))
                y = (cy + 20 if dy > 0 else cy - h - 20)
                y = int(_clamp(y, g.top() + 8, g.bottom() - h - 8))
            else:
                # Near the exact centre, open the chat on the screen's centre
                # so it reads as a modal page instead of an anchored panel.
                x = int(_clamp(screen_cx - w / 2, g.left() + 8, g.right() - w - 8))
                y = int(_clamp(screen_cy - h / 2, g.top() + 8, g.bottom() - h - 8))
            return QRect(x, y, w, h)
        # Hover keeps the same window bounds. It used to become a wide,
        # translucent panel; the resize was what shook the whole desktop widget.
        margin = (MINIMIZED_WINDOW - MINIMIZED_DIAMETER) // 2
        return QRect(self._rest.x() - margin, self._rest.y() - margin,
                     MINIMIZED_WINDOW, MINIMIZED_WINDOW)

    def _apply_geometry(self) -> None:
        target = self._target_rect(self._state)
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16_777_215, 16_777_215)
        self.setGeometry(target)
        self._layout_children()

    def _animate_to(self, state: str, duration: int = 220) -> None:
        if self._anim is not None:
            try:
                self._anim.stop()
                self._anim.finished.disconnect()
            except Exception:
                pass
            self._anim = None
        old_state = self._state
        if state == "expanded":
            self._exp_t = 0.0
            self._chat_dirty = True
        elif old_state == "expanded":
            self._exp_t = 1.0
        if state != old_state:
            self._hide_popups()
        self._state = state
        self._anim_target = state
        self._animating = True
        target = self._target_rect(state)
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16_777_215, 16_777_215)
        anim = QPropertyAnimation(self, b"geometry", self)
        anim.setDuration(duration)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self.geometry())
        anim.setEndValue(target)
        anim.valueChanged.connect(self._on_transition_frame)
        anim.finished.connect(self._finish_transition)
        self._anim = anim
        self._layout_children()
        anim.start()

    def _on_transition_frame(self) -> None:
        self._layout_children()
        self.update()

    def _finish_transition(self) -> None:
        target = self._target_rect(self._state)
        self.setGeometry(target)
        self._anim = None
        self._animating = False
        self._anim_target = None
        self._layout_children()
        self.update()

    def _place_controls_buttons(self, core: QPoint, animate: bool = False) -> None:
        """Place the four controls on the circle, preferring a full ring and
        using the nearest open arc when the core is pinned to an edge."""
        buttons = [self._quick_mic, self._quick_stop,
                   self._quick_sliders, self._quick_gear]
        w, h = CONTROL_BAR_W, CONTROL_BAR_H
        cx, cy = core.x(), core.y()
        side = 34
        margin = 2

        # Continuously rotate the arc toward the centre of the screen instead
        # of snapping to 0/90/180/270.  The angle is kept unwrapped so the
        # controls slide smoothly as JARVIS is dragged across the display.
        g = self._screen_rect()
        world = self.mapToGlobal(QPoint(self.width() // 2, self.height() // 2))
        dx = g.center().x() - world.x()
        dy = g.center().y() - world.y()

        if abs(dx) < 1.0 and abs(dy) < 1.0:
            candidate = -90.0
        else:
            candidate = math.degrees(math.atan2(dy, dx))

        previous = getattr(self, "_control_orientation", None)
        if previous is None:
            angle = candidate
        else:
            delta = ((candidate - previous + 180.0) % 360.0) - 180.0
            angle = previous + delta

        # On a corner, ease the orientation toward the exact diagonal. A
        # diagonal is perfectly symmetric; blending keeps the motion smooth
        # instead of snapping as the core crosses the corner boundary.
        left_space = world.x() - g.left()
        right_space = g.right() - world.x()
        top_space = world.y() - g.top()
        bottom_space = g.bottom() - world.y()

        corner_target = None
        if left_space < 90.0 and top_space < 90.0:
            corner_target = 45.0
            corner_distance = max(left_space, top_space)
        elif right_space < 90.0 and top_space < 90.0:
            corner_target = 135.0
            corner_distance = max(right_space, top_space)
        elif left_space < 90.0 and bottom_space < 90.0:
            corner_target = 315.0
            corner_distance = max(left_space, bottom_space)
        elif right_space < 90.0 and bottom_space < 90.0:
            corner_target = 225.0
            corner_distance = max(right_space, bottom_space)
        else:
            corner_distance = 90.0

        if corner_target is not None:
            # A wide, soft blend keeps the handoff continuous but makes the
            # arc land on the exact diagonal once JARVIS reaches the corner.
            raw = max(0.0, min(1.0, 1.0 - corner_distance / 100.0))
            blend = raw * raw * (3.0 - 2.0 * raw)
            delta = ((corner_target - angle + 180.0) % 360.0) - 180.0
            angle += delta * blend

        self._control_orientation = angle

        radius = 78
        offsets = (-60.0, -20.0, 20.0, 60.0)
        centres = [
            QPointF(cx + radius * math.cos(math.radians(angle + offset)),
                    cy + radius * math.sin(math.radians(angle + offset)))
            for offset in offsets
        ]

        # Shift the whole arc into the popup rather than stretching or
        # clipping it.  The shape and spacing stay constant at every angle,
        # including screen corners.
        min_x = min(p.x() for p in centres) - side / 2
        max_x = max(p.x() for p in centres) + side / 2
        min_y = min(p.y() for p in centres) - side / 2
        max_y = max(p.y() for p in centres) + side / 2

        shift_x = 0.0
        if min_x < margin:
            shift_x = margin - min_x
        elif max_x > w - margin:
            shift_x = (w - margin) - max_x
        shift_y = 0.0
        if min_y < margin:
            shift_y = margin - min_y
        elif max_y > h - margin:
            shift_y = (h - margin) - max_y

        positions = [
            QPoint(int(round(p.x() + shift_x - side / 2)),
                   int(round(p.y() + shift_y - side / 2)))
            for p in centres
        ]

        # During drag this is called often, so do not spawn another animation
        # every mouse step.  Geometry-only fades/state changes animate gently.
        if animate and getattr(self, "_controls_popup", None) is not None:
            for old in getattr(self, "_control_anims", []):
                try:
                    old.stop()
                except Exception:
                    pass
            self._control_anims = []

        for button, pos in zip(buttons, positions):
            x = int(_clamp(pos.x(), 2, w - side - 2))
            y = int(_clamp(pos.y(), 2, h - side - 2))
            target = QRect(x, y, side, side)
            if animate:
                anim = QPropertyAnimation(button, b"geometry", self)
                anim.setDuration(190)
                anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                anim.setStartValue(button.geometry())
                anim.setEndValue(target)
                anim.start()
                self._control_anims.append(anim)
            else:
                button.setGeometry(target)

    def _position_controls_popup(self, animate: bool = False) -> None:
        if not getattr(self, "_controls_popup", None):
            return
        g = self._screen_rect()
        center = self.mapToGlobal(QPoint(self.width() // 2, self.height() // 2))
        bar = self._controls_popup
        x = int(_clamp(center.x() - bar.width() // 2,
                       g.left(), g.right() - bar.width()))
        y = int(_clamp(center.y() - bar.height() // 2,
                       g.top(), g.bottom() - bar.height()))
        bar.move(x, y)
        self._place_controls_buttons(QPoint(center.x() - x, center.y() - y),
                                     animate=animate)

    def _show_controls_popup(self) -> None:
        bar = self._controls_popup
        if bar is None:
            return
        if getattr(self, "_fade_anim", None) is not None:
            try:
                self._fade_anim.stop()
            except Exception:
                pass
        self._position_controls_popup(animate=False)
        start = float(bar.windowOpacity()) if bar.isVisible() else 0.0
        bar.setWindowOpacity(start)
        bar.show()
        bar.raise_()

        anim = QPropertyAnimation(bar, b"windowOpacity", self)
        anim.setDuration(170)
        anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        anim.setStartValue(start)
        anim.setEndValue(1.0)
        anim.finished.connect(lambda: bar.setWindowOpacity(1.0))
        self._fade_anim = anim
        anim.start()

    def _hide_controls_popup(self, animate: bool = True) -> None:
        bar = self._controls_popup
        if bar is None:
            return
        if not animate:
            if getattr(self, "_fade_anim", None) is not None:
                try:
                    self._fade_anim.stop()
                except Exception:
                    pass
            bar.hide()
            bar.setWindowOpacity(1.0)
            return
        if getattr(self, "_fade_anim", None) is not None:
            try:
                self._fade_anim.stop()
            except Exception:
                pass
        if not bar.isVisible():
            bar.setWindowOpacity(1.0)
            return
        start = float(bar.windowOpacity())
        anim = QPropertyAnimation(bar, b"windowOpacity", self)
        anim.setDuration(140)
        anim.setEasingCurve(QEasingCurve.Type.InQuad)
        anim.setStartValue(start)
        anim.setEndValue(0.0)

        def _finish() -> None:
            bar.hide()
            bar.setWindowOpacity(1.0)

        anim.finished.connect(_finish)
        self._fade_anim = anim
        anim.start()

    def _exit_hover(self) -> None:
        """Leave hover mode without moving the reactor window."""
        if self._state != "hover":
            return
        self._state = "minimized"
        self._hide_controls_popup()
        self._hide_popups()
        self._layout_children()
        self.update()

    def _layout_children(self) -> None:
        w, h = self.width(), self.height()
        expanded = self._state == "expanded"
        hover = self._state == "hover"

        show_expanded = expanded and (not self._animating or self._exp_t > 0.28)
        has_update = bool(self._pending_update and getattr(self._pending_update, "available", False))
        self._chat.setVisible(show_expanded and self._active_tab == "chat")
        if self._swarm_panel is not None:
            self._swarm_panel.setVisible(show_expanded and self._active_tab == "swarm")
        self._tab_chat_btn.setVisible(show_expanded)
        self._tab_swarm_btn.setVisible(show_expanded)
        self._update_banner.setVisible(show_expanded and has_update)
        self._input.setVisible(show_expanded)
        for b in self._bar_buttons:
            b.setVisible(show_expanded)

        if expanded:
            self._tab_chat_btn.setGeometry(22, EXPANDED_STAGE - 32, 64, 22)
            self._tab_swarm_btn.setGeometry(92, EXPANDED_STAGE - 32, 102, 22)
            top_pad = 8
            if has_update:
                self._update_banner.setGeometry(22, EXPANDED_STAGE + 4, w - 44, 24)
                top_pad = 34
            body_rect = QRect(
                22, EXPANDED_STAGE + top_pad,
                w - 44, max(110, h - EXPANDED_STAGE - (116 + top_pad)),
            )
            self._chat.setGeometry(body_rect)
            if self._swarm_panel is not None:
                self._swarm_panel.setGeometry(body_rect)
            self._input.setGeometry(22, h - 108, w - 44, 36)
            by = h - 52
            self._bar_mic.move(24, by + 3)
            self._bar_stop.move(64, by + 3)
            self._bar_sliders.move(104, by + 3)
            self._bar_gear.move(144, by + 3)
            self._bar_power.move(w - 56, by + 3)
            self._update_toast.hide()
        else:
            self._hide_popups()
            if has_update and self.isVisible():
                self._position_update_toast()
                self._update_toast.show()
            else:
                self._update_toast.hide()

        if hover:
            if not self._controls_popup.isVisible():
                self._show_controls_popup()
            else:
                self._position_controls_popup()
        else:
            self._hide_controls_popup()

    def _utility_panel(self, kind: str):
        return self._setup_panel if kind == "gear" else self._controls_panel

    def _hide_popup(self, kind: str) -> None:
        panel = self._utility_panel(kind)
        if panel is not None and getattr(self, "_drawer_host", None) is not None:
            if self._drawer_host.stack.currentWidget() == panel:
                self._drawer_host.hide()

    def _hide_popups(self) -> None:
        self._hide_popup("gear")
        self._hide_popup("sliders")

    def _on_utility_child_closed(self, page=None) -> None:
        """A settings sub-page closed: close the parent menu with it."""
        host = getattr(self, "_drawer_host", None)
        if host is None or not host.isVisible():
            return
        # Guard against the Hide events fired while we hide the shell itself.
        host._closing = True
        try:
            self._hide_utility_host(play_sound=False)
        finally:
            host._closing = False
        for kind in ("gear", "sliders"):
            self._icon_hover[kind] = False
            self._panel_hover[kind] = False
        self._drawer_host_hover = False
        if self._leave_timer is not None:
            self._leave_timer.stop()

    def _watch_utility_host(self) -> None:
        from gui.qt_safe import is_alive
        host = getattr(self, "_drawer_host", None)
        if not is_alive(host) or not host.isVisible():
            return
        current = host.stack.currentWidget()
        if not is_alive(current):
            host.hide()
            return
        if not current.isVisible():
            self._on_utility_child_closed()

    def _utility_child_visible(self) -> bool:
        host = getattr(self, "_drawer_host", None)
        if host is None or not host.isVisible():
            return False
        current = host.stack.currentWidget()
        return bool(current is not None and current.isVisible())

    def _utility_child_dirty(self) -> bool:
        host = getattr(self, "_drawer_host", None)
        if host is None:
            return False
        current = host.stack.currentWidget()
        if current is None or current in (self._setup_panel, self._controls_panel):
            return False
        checker = getattr(current, "has_unsaved_changes", None)
        return bool(callable(checker) and current.isVisible() and checker())

    def _play_unsaved_chime(self) -> None:
        """A short, quiet two-tone 'save first' chime instead of Windows' harsh beep."""
        try:
            import math as _math
            import wave
            from PyQt6.QtCore import QUrl
            from PyQt6.QtMultimedia import QSoundEffect

            path = Path(tempfile.gettempdir()) / "jarvis_unsaved_chime.wav"
            if not path.exists():
                rate = 22050
                notes = ((660.0, 0.12), (495.0, 0.18))
                samples: list[int] = []
                for frequency, seconds in notes:
                    count = int(rate * seconds)
                    for i in range(count):
                        t = i / rate
                        fade = min(1.0, i / (rate * 0.012), (count - i) / (rate * 0.025))
                        value = _math.sin(2 * _math.pi * frequency * t) * fade
                        value += 0.35 * _math.sin(2 * _math.pi * frequency * 2 * t) * fade
                        samples.append(int(max(-1.0, min(1.0, value)) * 0.32 * 32767))
                with wave.open(str(path), "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(rate)
                    wav.writeframes(b"".join(int(v).to_bytes(2, "little", signed=True)
                                             for v in samples))
            player = getattr(self, "_unsaved_chime", None)
            if player is None:
                player = QSoundEffect(self)
                player.setSource(QUrl.fromLocalFile(str(path)))
                player.setVolume(0.55)
                self._unsaved_chime = player
            player.play()
        except Exception:
            try:
                import winsound
                winsound.MessageBeep()
            except Exception:
                QApplication.beep()

    def _hide_utility_host(self, *, play_sound: bool = True) -> bool:
        """Hide the active settings page, unless it has unsaved work."""
        if getattr(self, "_drawer_host", None) is None:
            return True
        if self._utility_child_dirty():
            if play_sound:
                self._play_unsaved_chime()
            return False
        self._drawer_host.hide()
        return True

    def _popup_rect(self, panel, size) -> QRect:
        g = self._screen_rect()
        w, h = size.width(), size.height()
        # The drawer belongs beside the controls popup, not over the reactor.
        anchor = self._controls_popup if (
            self._state == "hover" and self._controls_popup.isVisible()
        ) else self
        cy = anchor.geometry().center().y()
        y = int(_clamp(cy - h // 2, g.top() + 8, g.bottom() - h - 8))
        controls_on_right = anchor is not self and anchor.x() >= self.x()
        if controls_on_right:
            x = anchor.x() + anchor.width() + 10
            if x + w > g.right() - 8:
                x = anchor.x() - w - 10
        else:
            x = anchor.x() - w - 10
            if x < g.left() + 8:
                x = anchor.x() + anchor.width() + 10
        if x < g.left() + 8 or x + w > g.right() - 8:
            x = int(_clamp(self.x() + self.width() // 2 - w // 2,
                           g.left() + 8, g.right() - w - 8))
        return QRect(x, y, w, h)

    def _show_popup(self, kind: str) -> None:
        panel = self._utility_panel(kind)
        host = getattr(self, "_drawer_host", None)
        if panel is None or host is None:
            return
        other = "sliders" if kind == "gear" else "gear"
        self._return_panel = panel
        host.setFixedSize(440, 508)
        host.setGeometry(self._popup_rect(host, host.size()))
        host.show_page(panel, 440, 508)
        self._hide_popup(other)

    # Travel window and hover margin: leaving the settings icon must not slam
    # the menu shut before the mouse reaches it. The cursor counts as "still
    # going there" while it is inside, or within this many pixels of, the menu.
    _POPUP_HIDE_DELAY_MS = 400
    _POPUP_HITBOX_PAD = 18

    def _schedule_popup_hide(self, kind: str) -> None:
        QTimer.singleShot(self._POPUP_HIDE_DELAY_MS,
                          lambda: self._maybe_hide_popup(kind))

    def _maybe_hide_popup(self, kind: str) -> None:
        if self._icon_hover.get(kind, False) or self._panel_hover.get(kind, False):
            return
        host = getattr(self, "_drawer_host", None)
        if host is not None and host.isVisible():
            cur = host.stack.currentWidget()
            if cur is not None and cur not in (self._setup_panel, self._controls_panel):
                if cur.isVisible():
                    # A sub-page is open; icon hover timers have no say over it.
                    return
                # A late timer outlived the sub-page: dismiss the shell now,
                # rather than leaving its parent menu up to close at random.
                self._on_utility_child_closed()
                return

        panel = self._utility_panel(kind)
        if (host is not None and host.isVisible() and panel is not None
                and host.stack.currentWidget() is panel):
            # Enlarged hitbox: over the menu, or crossing the gap towards it.
            if (self._drawer_host_hover
                    or host.frameGeometry().adjusted(
                        -self._POPUP_HITBOX_PAD, -self._POPUP_HITBOX_PAD,
                        self._POPUP_HITBOX_PAD, self._POPUP_HITBOX_PAD
                    ).contains(QCursor.pos())):
                self._schedule_popup_hide(kind)
                return
        self._hide_popup(kind)
        if self._state == "hover" and not self.underMouse() and self._leave_timer is not None:
            self._leave_timer.start()

    def _on_utility_hover(self, kind: str, hovered: bool) -> None:
        self._icon_hover[kind] = bool(hovered)
        if hovered:
            if self._state in ("hover", "expanded"):
                self._show_popup(kind)
        else:
            self._schedule_popup_hide(kind)

    def _toggle_popup(self, kind: str) -> None:
        panel = self._utility_panel(kind)
        if panel is None:
            return
        if panel.isVisible():
            self._hide_popup(kind)
        else:
            self._icon_hover[kind] = False
            self._panel_hover[kind] = False
            self._show_popup(kind)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt naming
        if obj is self._controls_popup:
            if event.type() == QEvent.Type.Enter:
                self._controls_hover = True
            elif event.type() == QEvent.Type.Leave:
                self._controls_hover = False
                if self._state == "hover" and self._leave_timer is not None:
                    self._leave_timer.start()
            return False
        if obj is self._drawer_host:
            if event.type() == QEvent.Type.Enter:
                self._drawer_host_hover = True
            elif event.type() == QEvent.Type.Leave:
                self._drawer_host_hover = False
                # Avoid stale host pages making JARVIS impossible to collapse.
                if self._state == "hover" and self._leave_timer is not None:
                    self._leave_timer.start()
            return False
        if obj is self._setup_panel:
            kind = "gear"
        elif obj is self._controls_panel:
            kind = "sliders"
        else:
            return super().eventFilter(obj, event)
        if event.type() == QEvent.Type.Enter:
            self._panel_hover[kind] = True
        elif event.type() == QEvent.Type.Leave:
            self._panel_hover[kind] = False
            self._schedule_popup_hide(kind)
        return False

    # ── state machine ─────────────────────────────────────────────────────
    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        self._leave_timer.stop()
        if self._state == "minimized":
            self._hover_timer.start()

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self._hover_timer.stop()
        if self._state == "hover":
            self._leave_timer.start()

    def _enter_hover(self) -> None:
        self._hover_timer.stop()
        if self._state != "minimized" or self._press_global is not None:
            return
        self._state = "hover"
        # No resize: the controls popup appears beside the stable reactor.
        self._layout_children()
        self.update()

    def _child_page_open(self) -> bool:
        """True while a sub-page (Engine & Providers, Customise, …) is showing.

        Child pages are not hover popups: they were opened by a click and have
        their own CLOSE button, so the hover state machine must never treat
        the cursor leaving them as 'the user looked away'."""
        host = getattr(self, "_drawer_host", None)
        if host is None or not host.isVisible():
            return False
        current = host.stack.currentWidget()
        return bool(current is not None
                    and current not in (self._setup_panel, self._controls_panel)
                    and current.isVisible())

    def _maybe_leave_hover(self) -> None:
        if self._state != "hover":
            return
        if self._press_global is not None or self._dragging:
            return
        if self._child_page_open():
            # A clicked-open sub-page stays until the user closes it, even
            # when the shell moves away from under the pointer (it re-centres
            # to fit the screen) or the pointer wanders off entirely.
            return
        if (self.underMouse() or self._controls_hover
                or self._drawer_host_hover
                or any(self._panel_hover.values())):
            return
        # A page is allowed to remain open only while the pointer is on it.
        host = getattr(self, "_drawer_host", None)
        if host is not None and host.isVisible() and host.underMouse():
            return
        if any(p is not None and p.underMouse() for p in (self._setup_panel, self._controls_panel)):
            return
        if not self._hide_utility_host(play_sound=False):
            return
        self._exit_hover()

    def _set_keyboard_mode(self, enabled: bool) -> None:
        flags = self.windowFlags()
        no_focus = bool(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
        if enabled and no_focus:
            flags &= ~Qt.WindowType.WindowDoesNotAcceptFocus
        elif not enabled and not no_focus:
            flags |= Qt.WindowType.WindowDoesNotAcceptFocus
        else:
            return
        self.setWindowFlags(flags)
        self.show()
        self.raise_()

    def expand(self) -> None:
        if self._state == "expanded":
            return
        if not self._hide_utility_host(play_sound=True):
            return
        self._hide_controls_popup()
        self._hide_popups()
        self._set_keyboard_mode(True)
        self._animate_to("expanded", 260)
        self._refresh_chat(force=True)
        self._input.setFocus()
        self.update()

    def collapse(self) -> None:
        if self._state != "expanded":
            return
        if not self._hide_utility_host(play_sound=True):
            return
        self._hide_controls_popup()
        self._hide_popups()
        self._animate_to("minimized", 240)
        self._set_keyboard_mode(False)
        save_position(self._rest.x(), self._rest.y())

    def toggle_expand(self) -> None:
        self.expand() if self._state != "expanded" else self.collapse()

    # ── mouse: drag / click ───────────────────────────────────────────────
    def _over_header(self, y: int) -> bool:
        return self._state == "expanded" and y < EXPANDED_STAGE

    def _over_expanded_core(self, pos: QPoint) -> bool:
        dx = pos.x() - (self.width() - 72)
        dy = pos.y() - 56
        return self._state == "expanded" and dx * dx + dy * dy <= 38 * 38

    def _over_core(self, pos: QPoint) -> bool:
        """Return True only for the visible reactor, not empty margin or buttons."""
        if self._state == "expanded":
            return self._over_expanded_core(pos)
        radius = max(self._diameter, MINIMIZED_DIAMETER) / 2 + 4
        dx = pos.x() - self.width() / 2
        dy = pos.y() - self.height() / 2
        return dx * dx + dy * dy <= radius * radius

    def mousePressEvent(self, event) -> None:  # noqa: N802
        # ── Deliberate right-click gestures on the reactor core ────────────
        # Ctrl+Shift+right  → quit SLIGHTY (Ctrl+Q was dropped: other apps
        #                     own that chord). Confirmation is in the window.
        # Ctrl+right        → click-through: this window stops accepting
        #                     input, so clicks land on the apps below it.
        if event.button() == Qt.MouseButton.RightButton:
            mods = event.modifiers()
            if (mods & Qt.KeyboardModifier.ControlModifier
                    and self._over_core(event.position().toPoint())):
                if mods & Qt.KeyboardModifier.ShiftModifier:
                    self.quit_requested.emit()
                else:
                    self.toggle_click_through()
                event.accept()
                return
        if event.button() == Qt.MouseButton.MiddleButton and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            pos = event.position().toPoint()
            if self._over_core(pos):
                self._button("close")
                event.accept()
                return
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        if self._anim is not None:
            self._finish_transition()
        if self._state == "expanded" and not self._over_header(event.position().y()):
            super().mousePressEvent(event)
            return
        self._press_global = event.globalPosition().toPoint()
        self._win_origin = self.pos()
        self._moved = False
        self._dragging = False
        if self._state == "minimized" or self._state == "hover":
            self._drag_core = QPointF(self.width() / 2, self.height() / 2)
        else:
            self._drag_core = None
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press_global is None:
            super().mouseMoveEvent(event)
            return
        delta = event.globalPosition().toPoint() - self._press_global
        if not self._dragging and delta.manhattanLength() > 4:
            self._dragging = True
            self._moved = True
        if self._dragging:
            self.move(self._win_origin + delta)
            if self._state == "hover":
                self._position_controls_popup()
                self._hide_popups()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._press_global is None:
            super().mouseReleaseEvent(event)
            return
        was_drag = self._dragging
        pos = event.position().toPoint()
        self._press_global = None
        self._dragging = False
        if was_drag:
            g = self._screen_rect()
            if self._state == "expanded":
                # keep the panel fully on screen; move rest anchor with it
                x = int(_clamp(self.x(), g.left() + 8, g.right() - self.width() - 8))
                y = int(_clamp(self.y(), g.top() + 8, g.bottom() - self.height() - 8))
                self.move(x, y)
                self._rest = QPoint(x + self.width() - 72 - MINIMIZED_DIAMETER // 2,
                                    y + 56 - MINIMIZED_DIAMETER // 2)
            else:
                core = self._drag_core
                if core is None:
                    core = QPointF(self.width() / 2, self.height() / 2)
                self._rest = QPoint(
                    int(self.x() + core.x() - MINIMIZED_DIAMETER / 2),
                    int(self.y() + core.y() - MINIMIZED_DIAMETER / 2),
                )
                self._clamp_rest()
                self._apply_geometry()
            save_position(self._rest.x(), self._rest.y())
            if self._state == "hover" and not self.underMouse():
                self._leave_timer.start()
            event.accept()
            return
        if self._state == "expanded":
            self.collapse()
        else:
            self.expand()
        event.accept()

    # ── buttons ───────────────────────────────────────────────────────────
    def point_over_core_global(self, x: int, y: int) -> bool:
        """True only over the visible reactor core itself.

        The mouse hook reports PHYSICAL screen pixels, while Qt's geometry()
        is virtualised on a scaled Windows display (here they differ by
        ~300px!). GetWindowRect on our own HWND gives the real rect, so the
        click is compared in the same coordinate space the mouse uses.
        """
        if not self._click_through:
            return False
        try:
            import ctypes
            from ctypes import wintypes
            class _RECT(ctypes.Structure):
                _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                            ("right", wintypes.LONG), ("bottom", wintypes.LONG)]
            rect = _RECT()
            ctypes.windll.user32.GetWindowRect(int(self.winId()),
                                               ctypes.byref(rect))
            cx = (rect.left + rect.right) / 2
            cy = (rect.top + rect.bottom) / 2
        except Exception:
            g = self.geometry()
            cx = g.left() + g.width() / 2
            cy = g.top() + g.height() / 2
        return (x - cx) ** 2 + (y - cy) ** 2 <= 70 ** 2

    def set_activity_indicators(self, cam: bool, screen: bool, voice_lock: bool | None = None) -> None:
        """Mirror the main HUD's camera/screen/voice-lock state into the floating panel."""
        cam, screen = bool(cam), bool(screen)
        vl = self._voice_lock_active if voice_lock is None else bool(voice_lock)
        if cam != self._cam_active or screen != self._screen_active or vl != self._voice_lock_active:
            self._cam_active, self._screen_active, self._voice_lock_active = cam, screen, vl
            self.update()

    def show_swarm_update(self, snap: list[dict]) -> None:
        self.swarm_in.emit(list(snap or []))

    def show_update_available(self, info) -> None:
        self.update_in.emit(info)

    def _apply_update_info(self, info) -> None:
        if info is None or not getattr(info, "available", False):
            self._pending_update = None
            self._update_banner.hide()
            self._update_toast.hide()
            self._layout_children()
            return
        self._pending_update = info
        ver = getattr(info, "latest_version", "") or "new"
        msg = f"⬆ Newer version detected (v{ver}) — click this to update"
        self._update_banner.setText(msg)
        self._update_toast.setText(msg)
        self._update_toast.adjustSize()
        self._layout_children()
        self.update()

    def _position_update_toast(self) -> None:
        self._update_toast.adjustSize()
        g = self._screen_rect()
        tw, th = self._update_toast.width(), self._update_toast.height()
        cx = self.x() + self.width() // 2
        x = int(_clamp(cx - tw // 2, g.left() + 8, g.right() - tw - 8))
        y = self.y() - th - 6
        if y < g.top() + 8:
            y = min(g.bottom() - th - 8, self.y() + self.height() + 6)
        self._update_toast.move(x, y)

    def _on_update_banner_clicked(self) -> None:
        if self._engine is not None and hasattr(self._engine, "_open_updates"):
            self._update_toast.hide()
            self._engine._open_updates(self._pending_update, auto_start=True)

    def moveEvent(self, event) -> None:  # noqa: N802
        super().moveEvent(event)
        if getattr(self, "_update_toast", None) is not None and self._update_toast.isVisible():
            self._position_update_toast()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        if getattr(self, "_update_toast", None) is not None:
            self._update_toast.hide()

    def closeEvent(self, event) -> None:  # noqa: N802
        if getattr(self, "_update_toast", None) is not None:
            self._update_toast.hide()
        super().closeEvent(event)

    def _apply_swarm(self, snap: list[dict]) -> None:
        active = sum(
            1 for t in (snap or [])
            if t.get("status") in ("running", "queued", "scheduled", "waiting_quota")
        )
        self._swarm_active_count = active
        self._tab_swarm_btn.setText(f"SWARM ({active})" if active else f"SWARM ({len(snap or [])})")
        self._update_tab_styles()
        if self._swarm_panel is not None:
            self._swarm_panel.set_tasks(snap or [])

    def _set_tab(self, tab: str) -> None:
        self._active_tab = "swarm" if tab == "swarm" else "chat"
        self._update_tab_styles()
        self._layout_children()
        self.update()

    def _update_tab_styles(self) -> None:
        for btn, key in ((self._tab_chat_btn, "chat"), (self._tab_swarm_btn, "swarm")):
            sel = self._active_tab == key
            glow = key == "swarm" and self._swarm_active_count > 0
            border_c = C.GREEN if glow else (C.PRI if sel else C.BORDER)
            bg = f"rgba({PRI.red()}, {PRI.green()}, {PRI.blue()}, {0.26 if sel else 0.08})"
            fg = C.WHITE if sel else (C.GREEN if glow else C.TEXT_DIM)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {bg}; color: {fg};
                    border: 1px solid {border_c}; border-radius: 11px;
                    font-family: 'Segoe UI'; font-size: 9px; font-weight: bold;
                    letter-spacing: 0.8px; padding: 0 8px;
                }}
                QPushButton:hover {{ border: 1px solid {C.PRI}; color: {C.WHITE}; }}
            """)

    def _on_swarm_view_task(self, tid: str) -> None:
        try:
            from core.swarm import desktop
            eng = desktop.engine()
            task = eng.get(tid) if eng else None
            if not task:
                return
            title = task.get("title") or tid
            res = (task.get("result") or task.get("error") or "").strip()
            pdir = task.get("project_dir") or ""
            msg = f"[{task.get('agent', 'agent').upper()}] {title}\n{res[:1400]}"
            if pdir:
                msg += f"\nFolder: {pdir}"
            self.stream_chat("system", msg, final=True)
            self._set_tab("chat")
        except Exception:
            pass

    def set_menu_opacity(self, value: float) -> None:
        """Live preview/set of the glass opacity from the Appearance page."""
        try:
            self._menu_opacity = max(0.30, min(1.0, float(value)))
        except (TypeError, ValueError):
            self._menu_opacity = 0.5
        self.update()

    def toggle_click_through(self, on: bool | None = None) -> None:
        """Toggle click-through on/off with ONE gesture: Ctrl+right-click on
        the core. While it is on the overlay ignores all input, so a Windows
        mouse guard watches for that same gesture over the core and calls
        restore_input() for us.
        """
        want = (not self._click_through) if on is None else bool(on)
        if want == self._click_through:
            return
        self._click_through = want
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, want)
        self.show()   # Qt needs a re-show for a window-flag change to apply
        if want:
            self.write_log(
                "SYS: Click-through ON — half-transparent, clicks go to the "
                "apps below. Ctrl+right-click the core again to toggle back.")
        else:
            self.write_log("SYS: Click-through off — the core is clickable again.")

    def restore_input(self) -> None:
        """Undo click-through — only the guard's core gesture calls this."""
        if self._click_through:
            print("[JARVIS] Click-through restored", flush=True)
        self.toggle_click_through(False)

    def _button(self, kind: str) -> None:
        if kind == "mic":
            self._muted = not self._muted
            for b in (self._quick_mic, self._bar_mic):
                b.set_muted(self._muted)
            self.mute_toggled.emit(self._muted)
            self.update()
        elif kind == "stop":
            self.interrupt_requested.emit()
            self._pulse_active = True
            self._pulse = 0.0
        elif kind == "sliders":
            self._toggle_popup("sliders")
        elif kind == "gear":
            self._toggle_popup("gear")
        elif kind == "power":
            self.quit_requested.emit()      # full SLIGHTY shutdown
        elif kind == "close":
            if self._state == "expanded":
                self.collapse()
            else:
                self.hide()

    def _submit_input(self) -> None:
        text = self._input.text().strip()
        if not text:
            return
        self._input.clear()
        self.stream_chat("user", text, final=True)
        self.text_submitted.emit(text)

    # ── audio / state inlets ──────────────────────────────────────────────
    def _apply_level(self, level: float) -> None:
        self._level_target = _clamp(float(level), 0.0, 1.0)

    def _apply_visemes(self, frames, hop: float, at: float) -> None:
        if isinstance(frames, tuple) and len(frames) == 3:
            frames = [frames]
        self._vis_frames = list(frames)
        self._vis_hop = max(0.005, float(hop))
        self._vis_at = float(at)
        self._vis_taken = False

    def _apply_state(self, state: str) -> None:
        state = state.upper()
        self._status = state or "LISTENING"
        was = self._speaking
        self._thinking = state in ("THINKING", "PROCESSING")
        self._speaking = state in ("SPEAKING", "THINKING", "PROCESSING")
        if state == "SPEAKING" and not was:
            self._speak_t0 = time.time()
        if self._speaking:
            self._pulse_active = True
            self._pulse = 0.0
        self.update()

    # ── chat inlets ───────────────────────────────────────────────────────
    def _apply_chat(self, role: str, text: str, final: bool) -> None:
        role = role.lower()
        if role in ("jarvis", "assistant", "model"):
            role = "assistant"
        elif role in ("you", "user"):
            role = "user"
        else:
            role = "system"

        if role == "system":
            if text.strip():
                self._messages.append({"role": "system", "text": text.strip(), "streaming": False})
                self._chat_dirty = True
            return

        if final and not text:
            if self._messages and self._messages[-1]["role"] == role:
                self._messages[-1]["streaming"] = False
            self._stream_role = None
            self._chat_dirty = True
            self._maybe_refresh_chat()
            return

        if self._stream_role != role:
            self._messages.append({"role": role, "text": "", "streaming": True})
            self._stream_role = role
        msg = self._messages[-1]
        # Streaming chunks arrive as whole phrases, and Gemini Live's
        # transcription drops the space at the boundary: "JARVIS." +
        # "Temperature" glued into "JARVIS.Temperature". Neither side
        # carrying whitespace at the seam is a missing space, not a word.
        if msg["text"] and text and not msg["text"][-1].isspace() and not text[0].isspace():
            text = " " + text
        msg["text"] += text
        if final:
            self._messages[-1]["streaming"] = False
            self._stream_role = None
        self._chat_dirty = True
        if role == "assistant":
            self._pulse_active = True
            self._pulse = 0.0
        self._maybe_refresh_chat()

    def _apply_log(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if text.startswith(("SYS:", "ERR:")):
            self._messages.append({"role": "system", "text": text, "streaming": False})
            self._chat_dirty = True
            self._maybe_refresh_chat()

    def _maybe_refresh_chat(self) -> None:
        if self._state == "expanded":
            self._refresh_chat()

    def _highlight_word(self) -> int:
        if not self._speaking or self._state != "expanded":
            return -1
        msg = next((m for m in reversed(self._messages) if m["role"] == "assistant"), None)
        if not msg or not msg["text"]:
            return -1
        words = msg["text"].split()
        if not words:
            return -1
        idx = int((time.time() - self._speak_t0) * 3.1)
        return max(0, min(idx, len(words) - 1))

    def _refresh_chat(self, force: bool = False) -> None:
        if self._state != "expanded":
            return
        hl = self._highlight_word()
        if not force and not self._chat_dirty and hl == self._last_highlight:
            return
        self._last_highlight = hl
        self._chat_dirty = False

        sb = self._chat.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 24
        was_empty = not self._messages

        parts = [
            "<div style=\"font-family:'Segoe UI'; line-height:140%;\">"
        ]
        asst_seen = -1
        # find which assistant message the highlight applies to (the last one)
        last_asst = None
        for i, m in enumerate(self._messages):
            if m["role"] == "assistant":
                last_asst = i

        for i, m in enumerate(self._messages):
            role, text = m["role"], m["text"]
            if role == "system":
                is_err = text.startswith("ERR:") or "failed" in text.lower()
                pill_bg = "rgba(255, 77, 109, 0.14)" if is_err else "rgba(130, 187, 214, 0.08)"
                pill_fg = f"#{C.RED.lstrip('#')}" if is_err else f"#{C.TEXT_MED.lstrip('#')}"
                parts.append(
                    f"<div style='margin:4px 0 8px 0; padding:5px 9px; border-radius:7px; "
                    f"background:{pill_bg}; color:{pill_fg}; font-size:11px;'>"
                    f"{html.escape(text)}</div>"
                )
                continue
            if role == "user":
                parts.append(
                    f"<div style='margin:8px 0 8px 28px; padding:8px 11px; border-radius:10px; "
                    f"background:rgba({PRI.red()},{PRI.green()},{PRI.blue()},0.13); "
                    f"border:1px solid rgba({PRI.red()},{PRI.green()},{PRI.blue()},0.28);'>"
                    f"<div style='color:#{C.PRI.lstrip('#')}; font-weight:700; font-size:9px; "
                    f"letter-spacing:1.1px; margin-bottom:2px;'>YOU</div>"
                    f"<div style='color:#{C.WHITE.lstrip('#')};'>{html.escape(text)}</div></div>"
                )
                continue
            # assistant
            body = html.escape(text)
            if i == last_asst and hl >= 0:
                words = text.split()
                if words:
                    hl = min(hl, len(words) - 1)
                    safe = [html.escape(w) for w in words]
                    safe[hl] = (
                        f"<span style='background:rgba({PRI.red()},{PRI.green()},{PRI.blue()},0.75); color:#{C.DARK.lstrip('#')};"
                        " font-weight:600; border-radius:3px;'>" + safe[hl] + "</span>"
                    )
                    body = " ".join(safe)
            parts.append(
                f"<div style='margin:8px 18px 10px 0; padding:8px 12px; border-radius:10px; "
                f"background:rgba(16, 30, 48, 0.72); "
                f"border-left:3px solid #{C.PRI.lstrip('#')};'>"
                f"<div style='color:#{C.PRI.lstrip('#')}; font-weight:700; font-size:9px; "
                f"letter-spacing:1.1px; margin-bottom:2px;'>{html.escape(self._assistant_label)}</div>"
                f"<div style='color:#{C.WHITE.lstrip('#')};'>{body}</div></div>"
            )

        parts.append("</div>")
        self._chat.setHtml("".join(parts))
        if at_bottom or force or was_empty:
            sb.setValue(sb.maximum())

    # ── animation ─────────────────────────────────────────────────────────
    def _on_tick(self) -> None:
        now = time.time()
        tick_now = time.monotonic()
        dt = _clamp(tick_now - self._last_tick, 0.0, 0.10)
        self._last_tick = tick_now
        if self._reactor3d is not None:
            try:
                self._reactor3d.step(dt, self._speaking, self._thinking, self._muted)
            except Exception:
                self._reactor3d = None

        # level smoothing
        self._level += (self._level_target - self._level) * 0.25
        if self._level < 0.004:
            self._level = 0.0

        # breathing
        self._breath += (2 * math.pi / 3.0) * dt

        # ring spin: slow idle, faster while speaking/loud
        speed = 8.0 + (70.0 * self._level if self._speaking else 10.0 * self._level)
        self._spin = (self._spin + speed * dt) % 360.0

        # Adaptive frame pacing to keep idle/gaming CPU low
        active_anim = (
            self._speaking
            or self._thinking
            or self._animating
            or self._pulse_active
            or self._state != "minimized"
            or self._level > 0.03
            or self._level_target > 0.03
        )
        want_ms = 16 if active_anim else 80
        if self._tick.interval() != want_ms:
            self._tick.setInterval(want_ms)

        # viseme schedule
        if self._vis_frames:
            elapsed = now - self._vis_at
            idx = int(elapsed / self._vis_hop)
            if 0 <= idx < len(self._vis_frames):
                try:
                    lv, op, wd = self._vis_frames[idx]
                    self._level_target = _clamp(float(lv), 0.0, 1.0)
                    self._openness = _clamp(float(op), 0.0, 1.0)
                    self._width = _clamp(float(wd), -1.0, 1.0)
                except Exception:
                    pass
                self._vis_taken = True
            elif idx >= len(self._vis_frames):
                if elapsed > len(self._vis_frames) * self._vis_hop + 0.4:
                    self._vis_frames = []

        if self._pulse_active:
            self._pulse += 0.09
            if self._pulse >= 2 * math.pi:
                self._pulse_active = False
                self._pulse = 0.0

        # target diameter (core grows with amplitude, breathing when idle)
        if self._state == "minimized":
            base = MINIMIZED_DIAMETER
        elif self._state == "hover":
            base = HOVER_DIAMETER
        else:
            base = 56
        breathe = 1.0 + (0.035 * math.sin(self._breath) if not self._speaking else 0.0)
        amp = (0.20 * self._level if self._speaking else 0.07 * self._level)
        target = base * breathe * (1.0 + amp)
        self._diameter += (target - self._diameter) * 0.18

        if self._state == "expanded":
            self._exp_t = min(1.0, self._exp_t + 0.08)
            self._refresh_chat()
        elif self._exp_t > 0.0:
            self._exp_t = max(0.0, self._exp_t - 0.09)

        self.update()

    # ── painting ──────────────────────────────────────────────────────────
    def _core_colours(self) -> tuple[QColor, QColor]:
        """The same JARVIS state palette the HUD uses."""
        status = self._status.upper()
        if self._muted:
            return qcol(C.PRI_DIM), qcol(C.MUTED_C)
        if self._speaking:
            return qcol(C.PRI), qcol(C.ACC)
        if status in ("THINKING", "PROCESSING"):
            return qcol(C.PRI), qcol(C.ACC2)
        if status == "LISTENING":
            return qcol(C.PRI), qcol(C.GREEN)
        return qcol(C.PRI), qcol(C.PRI_DIM)

    def _paint_core_3d(self, p: QPainter, cx: float, cy: float, radius: float,
                       *, platform: bool, name: str = "") -> None:
        """Draw the supplied gui/reactor.py model, with compact mode for the
        desktop icon and full mode for the expanded panel."""
        if self._reactor3d is None:
            self._paint_reactor(p, cx, cy, radius)
            return
        main, acc = self._core_colours()
        live = (self._speaking or self._level > 0.04) and not self._muted
        # Quantise the cached geometry.  Reactor3D caches its static layers on
        # (cx, cy, r); a continuous 0.1 px breathing value otherwise rebuilds
        # those layers on nearly every frame, which is what made the core
        # shimmer/shake on scaled displays.
        scene_r = radius if platform else radius * 0.88
        scene_r = math.floor(scene_r / 3.0 + 0.5) * 3.0
        if not platform:
            glow = QRadialGradient(QPointF(cx, cy), radius * 1.25)
            glow.setColorAt(0.0, QColor(main.red(), main.green(), main.blue(),
                                        int(44 + 72 * self._level)))
            glow.setColorAt(0.55, QColor(main.red(), main.green(), main.blue(),
                                         int(13 + 24 * self._level)))
            glow.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(glow))
            p.drawEllipse(QPointF(cx, cy), radius * 1.25, radius * 1.25)
        try:
            self._reactor3d.paint(
                p, cx, cy, scene_r, main, acc, WHITE,
                self._level, live, name if platform else "",
                platform=platform,
            )
        except TypeError:
            # Older copies of reactor.py without the compact flag: keep the
            # full model rather than showing nothing.
            self._reactor3d.paint(
                p, cx, cy, radius, main, acc, WHITE,
                self._level, live, name if platform else "",
            )
    def _paint_reactor(self, p: QPainter, cx: float, cy: float, radius: float,
                       detail: bool = True) -> None:
        lvl = self._level
        width = self._width
        accent = _accent(lvl, width)
        glow_c = QColor(accent)

        # outer glow — tight, so the window stays see-through around the ring
        grad = QRadialGradient(QPointF(cx, cy), radius * 1.16)
        grad.setColorAt(0.0, QColor(glow_c.red(), glow_c.green(), glow_c.blue(),
                                    int(34 + 58 * lvl)))
        grad.setColorAt(0.62, QColor(glow_c.red(), glow_c.green(), glow_c.blue(),
                                     int(10 + 24 * lvl)))
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(cx, cy), radius * 1.16, radius * 1.16)

        # segmented outer ring — five arcs with wide gaps
        ring_r = radius * 0.94
        gap = 30.0 + 16.0 * abs(width) + 12.0 * lvl
        pen = QPen(accent)
        pen.setWidthF(max(2.0, radius * 0.095))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        rect = QRectF(cx - ring_r, cy - ring_r, ring_r * 2, ring_r * 2)
        for i in range(5):
            start = self._spin + i * 72.0 + 8.0
            span = max(10.0, 72.0 - gap)
            p.drawArc(rect, int(start * 16), int(span * 16))

        # a thin counter-rotating halo just outside the ring
        hpen = QPen(QColor(accent.red(), accent.green(), accent.blue(), 120))
        hpen.setWidthF(1.0)
        p.setPen(hpen)
        hr = radius * 1.03
        p.drawArc(QRectF(cx - hr, cy - hr, hr * 2, hr * 2),
                  int((-self._spin * 0.4) * 16), int(250 * 16))

        # tick marks — "frequency" teeth between the rings
        if detail:
            n = 20
            tpen = QPen(QColor(accent.red(), accent.green(), accent.blue(), 165))
            tpen.setWidthF(max(1.0, radius * 0.028))
            p.setPen(tpen)
            for i in range(n):
                a = math.radians(-self._spin * 0.6 + i * (360.0 / n))
                wob = 0.5 + 0.5 * math.sin(self._breath * 2 + i * 0.9)
                length = radius * (0.05 + 0.10 * lvl * wob)
                r0 = radius * 0.74
                r1 = r0 + length
                p.drawLine(
                    QPointF(cx + math.cos(a) * r0, cy + math.sin(a) * r0),
                    QPointF(cx + math.cos(a) * r1, cy + math.sin(a) * r1),
                )

        # inner ring (three arcs, counter-rotating)
        ir = radius * 0.62
        ipen = QPen(QColor(255, 240, 190, 225))
        ipen.setWidthF(max(1.4, radius * 0.045))
        ipen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(ipen)
        irect = QRectF(cx - ir, cy - ir, ir * 2, ir * 2)
        for i in range(3):
            start = -self._spin * 1.6 + i * 120.0 + 25.0
            p.drawArc(irect, int(start * 16), int(64 * 16))

        # sphere
        core_r = radius * 0.40
        sphere = QRadialGradient(
            QPointF(cx - core_r * 0.30, cy - core_r * 0.34), core_r * 1.7
        )
        sphere.setColorAt(0.0, QColor(255, 244, 198, 250))
        sphere.setColorAt(0.42, QColor(accent.red(), accent.green(), accent.blue(), 245))
        edge = accent.darker(150)
        sphere.setColorAt(1.0, QColor(edge.red(), edge.green(), edge.blue(), 230))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(sphere))
        p.drawEllipse(QPointF(cx, cy), core_r, core_r)

        # hot centre
        centre = QRadialGradient(QPointF(cx, cy), core_r * 0.85)
        centre.setColorAt(0.0, QColor(255, 255, 246, 250))
        centre.setColorAt(0.35, QColor(255, 238, 180, 215))
        centre.setColorAt(1.0, QColor(255, 215, 0, 0))
        p.setBrush(QBrush(centre))
        p.drawEllipse(QPointF(cx, cy), core_r * 0.85, core_r * 0.85)

        # speech pulse ring
        if self._pulse_active and self._state != "expanded":
            t = (self._pulse / (2 * math.pi))
            pr = radius * (1.02 + 0.55 * t)
            pc = QColor(255, 244, 190)
            pc.setAlpha(int(150 * (1.0 - t)))
            ppen = QPen(pc)
            ppen.setWidthF(1.8)
            p.setPen(ppen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), pr, pr)

    def _paint_glass(self, p: QPainter) -> None:
        w, h = self.width(), self.height()
        # 50%-transparent glass in click-through mode; otherwise the opacity
        # set by the Appearance page slider (saved in config) applies.
        alpha = int(255 * min(1.0, self._exp_t) * self._menu_opacity)

        panel = QPainterPath()
        panel.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 26, 26)

        # soft drop shadow inside the translucent window margin
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(8, 0, -1):
            col = QColor(0, 4, 8, int(11 * min(1.0, self._exp_t)))
            p.setBrush(col)
            p.drawRoundedRect(QRectF(i * 0.6, i * 0.6 + 2, w - i * 1.2, h - i * 1.2), 26, 26)

        def tinted(color: QColor, strength: float) -> QColor:
            c = QColor(color)
            c.setAlpha(int(strength * alpha))
            return c

        # Glass strengths belong to the theme; the user's Appearance opacity
        # scales them through `alpha` above.
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0.0, tinted(PANEL2, 0.95))
        grad.setColorAt(0.55, tinted(PANEL, 0.94))
        grad.setColorAt(1.0, tinted(DARK, 0.91))
        p.setBrush(QBrush(grad))
        border = tinted(PRI, 0.32)
        p.setPen(QPen(border, 1.2))
        p.drawPath(panel)

        # top sheen
        sheen = QLinearGradient(0, 0, 0, 150)
        sheen.setColorAt(0.0, tinted(WHITE, 0.12))
        sheen.setColorAt(1.0, tinted(WHITE, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(sheen))
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(1, 1, w - 2, min(EXPANDED_STAGE, h - 2)), 26, 26)
        p.save()
        p.setClipPath(clip)
        p.drawRect(QRectF(0, 0, w, EXPANDED_STAGE))
        p.restore()

        # cyan glow behind the reactor bay
        hg = QRadialGradient(QPointF(w - 84, 18), 230)
        hg.setColorAt(0.0, tinted(PRI, 0.18))
        hg.setColorAt(0.55, tinted(PRI, 0.055))
        hg.setColorAt(1.0, tinted(PRI, 0.0))
        p.setBrush(QBrush(hg))
        p.drawRect(QRectF(0, 0, w, EXPANDED_STAGE + 8))

        # header divider
        divider = tinted(BORDER_B, 0.72)
        p.setPen(QPen(divider, 1.0))
        p.drawLine(22, EXPANDED_STAGE - 8, w - 22, EXPANDED_STAGE - 8)
        p.drawLine(22, h - 68, w - 22, h - 68)

        def _with_alpha(color, fraction: float):
            c = QColor(color)
            c.setAlphaF(max(0.0, min(1.0, fraction)))
            return c

        # ── activity dots: mic / camera / screen ──────────────────────────────
        # Three colours, drawn above the header divider so you can tell at a
        # glance what SLIGHTY is currently using.
        dots = (
            ("MIC", not self._muted, GREEN, MUTED_C),
            ("LCK", self._voice_lock_active, ACC2 if self._voice_lock_active else PRI, TEXT_DIM),
            ("CAM", self._cam_active, ACC2, TEXT_DIM),
            ("SCR", self._screen_active, ACC, TEXT_DIM),
        )
        f = QFont("Bahnschrift", 7)
        f.setWeight(QFont.Weight.DemiBold)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        p.setFont(f)
        for i, (label, on, lit, dim) in enumerate(dots):
            x = 24.0 + i * 38.0
            y = 14.0
            col = lit if on else dim
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col if on else _with_alpha(dim, 0.35))
            p.drawEllipse(QPointF(x, y), 3.2, 3.2)
            p.setPen(QPen(_with_alpha(col, 0.9 if on else 0.4)))
            p.drawText(QRectF(x + 7, y - 7, 30, 14),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       label)

        # title
        p.setPen(tinted(PRI, 0.95))
        f = QFont("Bahnschrift", 14)
        f.setWeight(QFont.Weight.DemiBold)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 3.0)
        p.setFont(f)
        p.drawText(24, 34, self._assistant_label)

        # full reactor model in the header, projected with its base platform.
        # Pulled up: the header band is short now, so the core sits high
        # instead of leaving dead space between it and the chat.
        self._paint_core_3d(p, w - 72, 40, 24.0, platform=True, name="")

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        # Ctrl+right-click on the MINIMIZED core makes the core half-transparent
        # as well as click-through — you can see and use the apps underneath.
        # The expanded menu keeps its own Appearance-page opacity instead of
        # getting faded twice. Ctrl+right-click on the core toggles back.
        if self._click_through and self._state != "expanded":
            p.setOpacity(0.5)

        if self._state == "expanded" or self._exp_t > 0.01:
            self._paint_glass(p)
        else:
            w, h = self.width(), self.height()
            radius = self._diameter / 2.0
            cx, cy = w / 2.0, h / 2.0
            self._paint_core_3d(p, cx, cy, radius, platform=False, name="")

            # hover captions
            if self._state == "hover":
                caption = QColor(TEXT_MED)
                caption.setAlpha(155)
                p.setPen(caption)
                f = QFont("Segoe UI")
                f.setPixelSize(8)
                f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.6)
                p.setFont(f)
                for label, rect in self._hover_captions:
                    p.drawText(rect, Qt.AlignmentFlag.AlignHCenter, label)

            # drop feedback
            if self._drop_active:
                drop = QColor(PRI)
                drop.setAlpha(220)
                pen = QPen(drop)
                pen.setWidthF(1.6)
                pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                rr = radius + 5
                p.drawEllipse(QPointF(cx, cy), rr, rr)

        # expanded fade glow along the border
        if 0.0 < self._exp_t < 1.0:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 212, 255, int(28 * (1.0 - self._exp_t))))
            p.drawRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 26, 26)

        p.end()

    # ── drag & drop ───────────────────────────────────────────────────────
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            self._drop_active = True
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._drop_active = False
        self.update()
        event.accept()

    def dropEvent(self, event) -> None:  # noqa: N802
        self._drop_active = False
        self.update()
        if not event.mimeData().hasUrls():
            event.ignore()
            return
        urls = event.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if path:
                self.stream_chat("system", f"File received: {Path(path).name}", final=True)
                self.expand()
                self.file_dropped.emit(path)
        event.acceptProposedAction()

    # ── keyboard ──────────────────────────────────────────────────────────
    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            host = getattr(self, "_drawer_host", None)
            if host is not None and host.isVisible():
                # Escape closes the sub-page and its settings menu together.
                self._on_utility_child_closed()
                return
            if self._state == "expanded":
                self.collapse()
                return
        super().keyPressEvent(event)

    # ── icon ──────────────────────────────────────────────────────────────
    @staticmethod
    def make_icon(size: int = 64) -> QIcon:
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        if p.isActive():
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            g = QRadialGradient(QPointF(size / 2, size / 2), size / 2)
            g.setColorAt(0.0, QColor(216, 248, 255))
            g.setColorAt(0.45, QColor(0, 212, 255))
            g.setColorAt(1.0, QColor(0, 122, 153))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(g))
            p.drawEllipse(QPointF(size / 2, size / 2), size * 0.40, size * 0.40)
            pen = QPen(QColor(0, 212, 255, 220))
            pen.setWidthF(2.2)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(size / 2, size / 2), size * 0.46, size * 0.46)
            p.end()
        return QIcon(pm)
