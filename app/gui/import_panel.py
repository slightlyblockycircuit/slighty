"""Slighty V0.1.9 — Non-destructive older-version memory & settings importer overlay."""
from __future__ import annotations

import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from core.install_app import BASE_DIR, discover_older_installs, import_memory_from_dir
from gui.style import btn_css, px_font, scroll_css
from gui.theme import C
from gui.widgets import HoloPanel


class ImportMemoryOverlay(HoloPanel):
    """Floating dialog to safely copy memories/config from an older Slighty folder without deleting it."""

    closed = pyqtSignal()
    imported = pyqtSignal(str)
    _scan_sig = pyqtSignal(list)
    _OW, _OH = 460, 500

    def __init__(self, parent=None):
        super().__init__("IMPORT MEMORY", "MIGRATE OLDER VERSION", parent=parent, pad=12)
        self.setFixedSize(self._OW, self._OH)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

        self._scan_sig.connect(self._on_scan_done, Qt.ConnectionType.QueuedConnection)

        lay = self.body
        lay.setSpacing(8)

        info = QLabel(
            "Select an older Slighty folder below (or browse). "
            "Slighty will copy and merge its memories into this version — "
            "the older version folder is NEVER deleted or modified."
        )
        info.setWordWrap(True)
        info.setFont(px_font(9))
        info.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        lay.addWidget(info)

        self._list = QListWidget()
        self._list.setStyleSheet(
            scroll_css()
            + f" QListWidget {{ background: rgba(1, 15, 24, 190); color: {C.WHITE}; "
              f"border: 1px solid {C.BORDER}; border-radius: 6px; padding: 4px; }}"
              f" QListWidget::item {{ padding: 6px; border-radius: 4px; }}"
              f" QListWidget::item:selected {{ background: {C.PRI_GHO}; color: {C.PRI}; }}"
        )
        self._list.setFont(px_font(9))
        lay.addWidget(self._list, stretch=1)

        opts_css = f"QCheckBox {{ color: {C.TEXT}; background: transparent; }} QCheckBox::indicator {{ width: 14px; height: 14px; }}"
        self._chk_mem = QCheckBox("Long-term Memories, Routines & Task History")
        self._chk_mem.setChecked(True)
        self._chk_mem.setFont(px_font(9))
        self._chk_mem.setStyleSheet(opts_css)
        lay.addWidget(self._chk_mem)

        self._chk_cfg = QCheckBox("API Keys, Assistant Name & Engine Setup")
        self._chk_cfg.setChecked(True)
        self._chk_cfg.setFont(px_font(9))
        self._chk_cfg.setStyleSheet(opts_css)
        lay.addWidget(self._chk_cfg)

        self._chk_vp = QCheckBox("Voice Lock Speaker Profile & Extras (Reports / Voices)")
        self._chk_vp.setChecked(True)
        self._chk_vp.setFont(px_font(9))
        self._chk_vp.setStyleSheet(opts_css)
        lay.addWidget(self._chk_vp)

        self._status = QLabel("Scanning for older Slighty installations...")
        self._status.setWordWrap(True)
        self._status.setFont(px_font(9, QFont.Weight.DemiBold))
        self._status.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        lay.addWidget(self._status)

        row1 = QHBoxLayout()
        browse_btn = QPushButton("📁  BROWSE FOLDER...")
        browse_btn.setFixedHeight(32)
        browse_btn.setFont(px_font(9, QFont.Weight.Bold))
        browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_btn.setStyleSheet(btn_css("dim"))
        browse_btn.clicked.connect(self._browse)
        row1.addWidget(browse_btn)

        rescan_btn = QPushButton("↻  RESCAN")
        rescan_btn.setFixedHeight(32)
        rescan_btn.setFont(px_font(9, QFont.Weight.Bold))
        rescan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rescan_btn.setStyleSheet(btn_css("dim"))
        rescan_btn.clicked.connect(self.start_scan)
        row1.addWidget(rescan_btn)
        lay.addLayout(row1)

        row2 = QHBoxLayout()
        self._import_btn = QPushButton("📥  IMPORT SELECTED (KEEP OLD COPY)")
        self._import_btn.setFixedHeight(34)
        self._import_btn.setFont(px_font(10, QFont.Weight.Bold))
        self._import_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._import_btn.setStyleSheet(btn_css("on"))
        self._import_btn.clicked.connect(self._do_import)
        row2.addWidget(self._import_btn, stretch=2)

        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(34)
        close_btn.setFont(px_font(9, QFont.Weight.Bold))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._do_close)
        row2.addWidget(close_btn, stretch=1)
        lay.addLayout(row2)

        QTimer.singleShot(50, self.start_scan)

    def start_scan(self) -> None:
        from gui.qt_safe import is_alive
        self._status.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        self._status.setText("Scanning Desktop, Downloads, Documents & App Folders...")

        def _w():
            items = discover_older_installs(BASE_DIR)
            if is_alive(self):
                self._scan_sig.emit(items)

        threading.Thread(target=_w, daemon=True).start()

    def _on_scan_done(self, items: list) -> None:
        from gui.qt_safe import is_alive
        if not is_alive(self):
            return
        self._list.clear()
        for entry in items:
            self._add_entry(entry)
        if items:
            self._list.setCurrentRow(0)
            self._status.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
            self._status.setText(f"Found {len(items)} older Slighty folder(s). Select one and click Import.")
        else:
            self._status.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            self._status.setText("No older Slighty data detected automatically — use Browse Folder if needed.")

    def _add_entry(self, entry: dict) -> None:
        tags = []
        if entry.get("has_memory"):
            tags.append(f"Memory ({entry.get('memory_items', 0)} items)")
        if entry.get("has_config"):
            tags.append("Config/Keys")
        if entry.get("has_voice"):
            tags.append("Voice Lock")
        if entry.get("has_voices") or entry.get("has_reports"):
            tags.append("Voices/Reports")
        label = f"{entry['name']}  [{entry.get('version', 'older')}] — {', '.join(tags)}\n{entry['path']}"
        it = QListWidgetItem(label)
        it.setData(Qt.ItemDataRole.UserRole, entry["path"])
        self._list.addItem(it)

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Older Slighty Folder")
        if not folder:
            return
        from core.install_app import inspect_install
        info = inspect_install(Path(folder)) or {
            "path": folder,
            "name": Path(folder).name,
            "version": "manual",
            "has_memory": (Path(folder) / "memory").is_dir(),
            "memory_items": 0,
            "has_config": (Path(folder) / "config").is_dir(),
            "has_voice": False,
            "has_reports": False,
            "has_voices": False,
        }
        self._add_entry(info)
        self._list.setCurrentRow(self._list.count() - 1)
        self._status.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._status.setText(f"Selected: {folder}")

    def _do_import(self) -> None:
        cur = self._list.currentItem()
        if cur is None:
            self._status.setStyleSheet(f"color: {C.RED}; background: transparent;")
            self._status.setText("Select or browse to an older Slighty folder first.")
            return
        src_path = str(cur.data(Qt.ItemDataRole.UserRole) or "")
        ok, msg = import_memory_from_dir(
            src_path,
            BASE_DIR,
            include_memory=self._chk_mem.isChecked(),
            include_config=self._chk_cfg.isChecked(),
            include_voice_profile=self._chk_vp.isChecked(),
            include_extras=self._chk_vp.isChecked(),
        )
        self._status.setStyleSheet(f"color: {C.GREEN if ok else C.RED}; background: transparent;")
        self._status.setText(msg)
        if ok:
            self.imported.emit(msg)

    def _do_close(self) -> None:
        self.hide()
        self.closed.emit()
