"""Slighty V0.1.7 — GitHub software update panel (preserves personal files & memories)."""
from __future__ import annotations

import threading

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextEdit,
)

from core.updater import (
    CURRENT_VERSION,
    UpdateInfo,
    apply_update,
    check_for_updates,
    restart_application,
)
from gui.style import btn_css, px_font, scroll_css
from gui.theme import C
from gui.widgets import HoloPanel
from memory.config_manager import (
    get_auto_update_check_enabled,
    save_auto_update_check_enabled,
)


class UpdateOverlay(HoloPanel):
    """Checks GitHub for new Slighty releases and auto-updates safely."""

    closed = pyqtSignal()
    update_detected = pyqtSignal(object)
    _OW, _OH = 440, 520

    _check_done_sig = pyqtSignal(object)
    _progress_sig = pyqtSignal(str, int)
    _apply_done_sig = pyqtSignal(bool, str)

    def __init__(self, initial_info: UpdateInfo | None = None, auto_start: bool = False, parent=None):
        super().__init__("SOFTWARE UPDATE", f"V{CURRENT_VERSION}", parent=parent, pad=14)
        self.setFixedSize(self._OW, self._OH)
        self._info: UpdateInfo | None = initial_info
        self._busy = False

        self._check_done_sig.connect(self._on_check_done, Qt.ConnectionType.QueuedConnection)
        self._progress_sig.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self._apply_done_sig.connect(self._on_apply_done, Qt.ConnectionType.QueuedConnection)

        lay = self.body
        lay.setSpacing(8)

        self._version_lbl = QLabel(f"Installed version:  Slighty V{CURRENT_VERSION}")
        self._version_lbl.setFont(px_font(11, QFont.Weight.Bold))
        self._version_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(self._version_lbl)

        self._status_lbl = QLabel("Checking GitHub for updates...")
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setFont(px_font(10, QFont.Weight.DemiBold))
        self._status_lbl.setStyleSheet(f"color: {C.WHITE}; background: transparent;")
        lay.addWidget(self._status_lbl)

        self._auto_btn = QPushButton()
        self._auto_btn.setFixedHeight(30)
        self._auto_btn.setFont(px_font(10, QFont.Weight.Bold))
        self._auto_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._auto_btn.clicked.connect(self._toggle_auto_check)
        lay.addWidget(self._auto_btn)
        self._refresh_auto_btn()

        self._notes_box = QTextEdit()
        self._notes_box.setReadOnly(True)
        self._notes_box.setFont(px_font(10))
        self._notes_box.setStyleSheet(
            scroll_css()
            + f" QTextEdit {{ background: rgba(1, 15, 24, 190); color: {C.TEXT_MED}; "
              f"border: 1px solid {C.BORDER}; border-radius: 6px; padding: 8px; }}"
        )
        lay.addWidget(self._notes_box, stretch=1)

        preserve_lbl = QLabel(
            "Personal files preserved during update: API keys, config, Voice Lock profile, "
            "long-term memories, routines, reports, and downloaded voices."
        )
        preserve_lbl.setWordWrap(True)
        preserve_lbl.setFont(px_font(9))
        preserve_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addWidget(preserve_lbl)

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(10)
        self._bar.setStyleSheet(
            f"QProgressBar {{ background: {C.BAR_BG}; border: 1px solid {C.BORDER}; border-radius: 5px; }}"
            f"QProgressBar::chunk {{ background: {C.GREEN}; border-radius: 4px; }}"
        )
        self._bar.hide()
        lay.addWidget(self._bar)

        row = QHBoxLayout()
        self._check_btn = QPushButton("↻  CHECK FOR UPDATES")
        self._check_btn.setFixedHeight(34)
        self._check_btn.setFont(px_font(10, QFont.Weight.Bold))
        self._check_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._check_btn.setStyleSheet(btn_css("primary"))
        self._check_btn.clicked.connect(self.start_check)
        row.addWidget(self._check_btn, stretch=1)

        self._install_btn = QPushButton("⬇  UPDATE & RESTART")
        self._install_btn.setFixedHeight(34)
        self._install_btn.setFont(px_font(10, QFont.Weight.Bold))
        self._install_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._install_btn.setStyleSheet(btn_css("on"))
        self._install_btn.clicked.connect(self.start_install)
        self._install_btn.setEnabled(False)
        row.addWidget(self._install_btn, stretch=1)
        lay.addLayout(row)

        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(30)
        close_btn.setFont(px_font(10, QFont.Weight.Bold))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._do_close)
        lay.addWidget(close_btn)

        if initial_info is not None:
            self._on_check_done(initial_info)
            if auto_start and initial_info.available:
                QTimer.singleShot(150, self.start_install)
        else:
            QTimer.singleShot(80, self.start_check)

    def _refresh_auto_btn(self) -> None:
        on = get_auto_update_check_enabled()
        self._auto_btn.setText(
            "◉  CHECK ON LAUNCH: ON" if on else "◉  CHECK ON LAUNCH: OFF"
        )
        self._auto_btn.setStyleSheet(btn_css("on" if on else "off"))

    def _toggle_auto_check(self) -> None:
        want = not get_auto_update_check_enabled()
        save_auto_update_check_enabled(want)
        self._refresh_auto_btn()

    def start_check(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._check_btn.setEnabled(False)
        self._install_btn.setEnabled(False)
        self._status_lbl.setText("Checking GitHub (slightlyblockycircuit/slighty)...")
        self._status_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")

        def _worker():
            info = check_for_updates(timeout=8.0)
            from gui.qt_safe import is_alive
            if is_alive(self):
                self._check_done_sig.emit(info)

        threading.Thread(target=_worker, daemon=True, name="slighty-update-check").start()

    def _on_check_done(self, info: UpdateInfo) -> None:
        from gui.qt_safe import is_alive
        if not is_alive(self):
            return
        self._busy = False
        self._info = info
        self._check_btn.setEnabled(True)
        if info.error:
            self._status_lbl.setText(f"Could not check updates: {info.error}")
            self._status_lbl.setStyleSheet(f"color: {C.ACC}; background: transparent;")
            self._notes_box.setPlainText("Ensure internet access is available and try again.")
            self._install_btn.setEnabled(False)
            return

        if info.available:
            self._status_lbl.setText(
                f"Newer version detected: v{info.latest_version} (you have V{info.current_version})"
            )
            self._status_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
            self._notes_box.setPlainText(info.notes or f"Release: {info.release_name}")
            self._install_btn.setEnabled(bool(info.zip_url))
            self.update_detected.emit(info)
        else:
            self._status_lbl.setText(
                f"You are up to date (V{info.current_version}; latest on GitHub: v{info.latest_version})."
            )
            self._status_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
            self._notes_box.setPlainText(info.notes or "No newer release found on GitHub.")
            self._install_btn.setEnabled(False)

    def start_install(self) -> None:
        if self._busy or not (self._info and self._info.zip_url):
            return
        self._busy = True
        self._check_btn.setEnabled(False)
        self._install_btn.setEnabled(False)
        self._bar.setValue(5)
        self._bar.show()
        url = self._info.zip_url

        def _worker():
            from gui.qt_safe import is_alive
            ok, msg = apply_update(
                url,
                progress_cb=lambda m, p: self._progress_sig.emit(m, p) if is_alive(self) else None,
            )
            if is_alive(self):
                self._apply_done_sig.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True, name="slighty-update-apply").start()

    def _on_progress(self, msg: str, pct: int) -> None:
        from gui.qt_safe import is_alive
        if not is_alive(self):
            return
        self._status_lbl.setText(msg)
        self._bar.setValue(max(0, min(100, int(pct))))

    def _on_apply_done(self, ok: bool, msg: str) -> None:
        from gui.qt_safe import is_alive
        if not is_alive(self):
            return
        self._busy = False
        if ok:
            self._status_lbl.setText(f"{msg} Restarting Slighty...")
            self._status_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
            QTimer.singleShot(900, restart_application)
        else:
            self._status_lbl.setText(msg)
            self._status_lbl.setStyleSheet(f"color: {C.RED}; background: transparent;")
            self._check_btn.setEnabled(True)
            self._install_btn.setEnabled(True)

    def _do_close(self) -> None:
        self.hide()
        self.closed.emit()
