"""Slighty V0.1.9 — Uninstall confirmation overlay (in-app & Windows Apps uninstaller)."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
)

from core.install_app import BASE_DIR, get_standard_install_dir, uninstall_application
from gui.style import btn_css, px_font
from gui.theme import C
from gui.widgets import HoloPanel


class UninstallOverlay(HoloPanel):
    """Floating confirmation dialog for cleanly uninstalling Slighty."""

    closed = pyqtSignal()
    uninstalled = pyqtSignal(str)
    _OW, _OH = 440, 320

    def __init__(
        self,
        parent=None,
        *,
        target_dir: Path | None = None,
        quit_on_uninstall: bool = True,
    ):
        super().__init__("UNINSTALL SLIGHTY", "REMOVE APPLICATION", parent=parent, pad=14)
        self.setFixedSize(self._OW, self._OH)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

        std_dir = get_standard_install_dir()
        if target_dir is not None:
            self._target_dir = Path(target_dir).resolve()
        elif std_dir.exists():
            self._target_dir = std_dir
        else:
            self._target_dir = BASE_DIR.resolve()
        self._quit_on_uninstall = bool(quit_on_uninstall)

        lay = self.body
        lay.setSpacing(10)

        warn = QLabel(
            "This removes Slighty from Program Files, deletes Desktop & Start Menu "
            "shortcuts, and unregisters it from Windows Installed Apps."
        )
        warn.setWordWrap(True)
        warn.setFont(px_font(10))
        warn.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        lay.addWidget(warn)

        path_lbl = QLabel(f"Install location:\n{self._target_dir}")
        path_lbl.setWordWrap(True)
        path_lbl.setFont(px_font(9, QFont.Weight.DemiBold))
        path_lbl.setStyleSheet(
            f"color: {C.WHITE}; background: rgba(1, 15, 24, 190); "
            f"border: 1px solid {C.BORDER}; border-radius: 6px; padding: 8px;"
        )
        lay.addWidget(path_lbl)

        self._keep_data_chk = QCheckBox(
            "Back up memories, API keys & Voice Lock to Documents\\Slighty Backup"
        )
        self._keep_data_chk.setChecked(True)
        self._keep_data_chk.setFont(px_font(9))
        self._keep_data_chk.setStyleSheet(
            f"QCheckBox {{ color: {C.TEXT}; background: transparent; }} "
            f"QCheckBox::indicator {{ width: 14px; height: 14px; }}"
        )
        lay.addWidget(self._keep_data_chk)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        self._status.setFont(px_font(9, QFont.Weight.DemiBold))
        self._status.setStyleSheet(f"color: {C.RED}; background: transparent;")
        lay.addWidget(self._status)
        lay.addStretch(1)

        row = QHBoxLayout()
        self._uninstall_btn = QPushButton("🗑  UNINSTALL SLIGHTY")
        self._uninstall_btn.setFixedHeight(36)
        self._uninstall_btn.setFont(px_font(10, QFont.Weight.Bold))
        self._uninstall_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._uninstall_btn.setStyleSheet(
            f"QPushButton {{ background: rgba(255, 77, 109, 0.20); color: {C.RED}; "
            f"border: 1px solid {C.RED}; border-radius: 6px; padding: 0 12px; }}"
            f"QPushButton:hover {{ background: rgba(255, 77, 109, 0.34); color: #ffffff; }}"
        )
        self._uninstall_btn.clicked.connect(self._do_uninstall)
        row.addWidget(self._uninstall_btn, stretch=2)

        cancel_btn = QPushButton("CANCEL")
        cancel_btn.setFixedHeight(36)
        cancel_btn.setFont(px_font(9, QFont.Weight.Bold))
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(btn_css("dim"))
        cancel_btn.clicked.connect(self._do_close)
        row.addWidget(cancel_btn, stretch=1)
        lay.addLayout(row)

    def _do_uninstall(self) -> None:
        self._uninstall_btn.setEnabled(False)
        ok, msg = uninstall_application(
            self._target_dir,
            keep_user_data=self._keep_data_chk.isChecked(),
        )
        self._status.setStyleSheet(f"color: {C.GREEN if ok else C.RED}; background: transparent;")
        self._status.setText(msg)
        if ok:
            self.uninstalled.emit(msg)
            if self._quit_on_uninstall:
                QTimer.singleShot(450, QApplication.quit)
        else:
            self._uninstall_btn.setEnabled(True)

    def _do_close(self) -> None:
        self.hide()
        self.closed.emit()


def run_standalone_uninstall(target_dir: Path | None = None) -> int:
    """Entry point when invoked from Start Menu or Windows Settings -> Installed Apps."""
    app = QApplication.instance() or QApplication([])
    ov = UninstallOverlay(target_dir=target_dir, quit_on_uninstall=True)
    ov.setWindowFlags(
        Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
    )
    ov.closed.connect(app.quit)
    ov.show()
    screen = app.primaryScreen()
    if screen is not None:
        geo = screen.availableGeometry()
        ov.move(geo.center() - ov.rect().center())
    return app.exec()
