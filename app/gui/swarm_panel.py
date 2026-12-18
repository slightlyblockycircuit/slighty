"""Slighty V0.1.7 — Live parallel sub-agents monitor widget."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from gui.style import btn_css, px_font, scroll_css
from gui.theme import C

_STATUS_COLORS = {
    "running": lambda: C.GREEN,
    "queued": lambda: C.ACC2,
    "scheduled": lambda: C.PRI_DIM,
    "waiting_quota": lambda: C.ACC,
    "done": lambda: C.PRI,
    "failed": lambda: C.RED,
    "cancelled": lambda: C.TEXT_DIM,
}


class _AgentCard(QFrame):
    view_requested = pyqtSignal(str)
    finish_requested = pyqtSignal(str)
    cancel_requested = pyqtSignal(str)

    def __init__(self, task: dict, parent=None):
        super().__init__(parent)
        self._tid = task["id"]
        self._project_dir = task.get("project_dir") or ""
        status = str(task.get("status") or "queued").lower()
        role = str(task.get("agent") or "agent").upper()
        active = status in ("running", "queued", "scheduled", "waiting_quota")
        col = _STATUS_COLORS.get(status, lambda: C.PRI)()

        self.setObjectName("SwarmCard")
        self.setStyleSheet(f"""
            QFrame#SwarmCard {{
                background: rgba(1, 15, 24, 210);
                border: 1px solid {col if active else C.BORDER};
                border-radius: 8px;
            }}
        """)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)

        role_lbl = QLabel(role)
        role_lbl.setFont(px_font(9, QFont.Weight.Bold, spacing=1.0))
        role_lbl.setStyleSheet(
            f"color: {C.DARK}; background: {col}; border-radius: 4px; padding: 1px 6px;"
        )
        top.addWidget(role_lbl)

        status_lbl = QLabel(status.upper().replace("_", " "))
        status_lbl.setFont(px_font(9, QFont.Weight.Bold, spacing=0.8))
        status_lbl.setStyleSheet(f"color: {col}; background: transparent;")
        top.addWidget(status_lbl)

        top.addStretch()

        used = task.get("used") or {}
        rounds = int(used.get("rounds") or 0)
        secs = float(used.get("seconds") or 0.0)
        if active and task.get("started"):
            secs = max(secs, time.time() - float(task["started"]))
        meta_lbl = QLabel(f"{rounds}r · {secs:.0f}s")
        meta_lbl.setFont(px_font(9))
        meta_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        top.addWidget(meta_lbl)
        lay.addLayout(top)

        title = QLabel(str(task.get("title") or task.get("task") or "")[:90])
        title.setWordWrap(True)
        title.setFont(px_font(11, QFont.Weight.DemiBold))
        title.setStyleSheet(f"color: {C.WHITE}; background: transparent;")
        lay.addWidget(title)

        events = task.get("events") or []
        latest = next(
            (e["text"] for e in reversed(events) if e.get("kind") in ("tool", "progress", "finding", "state")),
            "",
        )
        if task.get("error"):
            latest = f"Error: {task['error']}"
        if latest:
            step_lbl = QLabel(latest[:130])
            step_lbl.setWordWrap(True)
            step_lbl.setFont(px_font(9))
            step_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            lay.addWidget(step_lbl)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        btns.addStretch()

        def _mk_btn(txt: str, cb, style_kind: str = "dim"):
            b = QPushButton(txt)
            b.setFixedHeight(22)
            b.setFont(px_font(9, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(btn_css(style_kind))
            b.clicked.connect(cb)
            btns.addWidget(b)
            return b

        if self._project_dir and Path(self._project_dir).exists():
            _mk_btn("FOLDER", lambda: self._open_folder(self._project_dir), "primary")
        if status == "done":
            _mk_btn("VIEW", lambda: self.view_requested.emit(self._tid), "primary")
        elif active:
            _mk_btn("WRAP UP", lambda: self.finish_requested.emit(self._tid), "dim")
            _mk_btn("CANCEL", lambda: self.cancel_requested.emit(self._tid), "off")
        lay.addLayout(btns)

    @staticmethod
    def _open_folder(path: str) -> None:
        try:
            if os.name == "nt":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception:
            pass


class SwarmPanel(QWidget):
    """Scrollable live list of parallel sub-agents with instant controls."""

    view_task = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tasks: list[dict] = []
        self.setStyleSheet("background: transparent;")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        hdr = QHBoxLayout()
        self._summary_lbl = QLabel("SUB-AGENT SWARM · IDLE")
        self._summary_lbl.setFont(px_font(10, QFont.Weight.Bold, spacing=1.2))
        self._summary_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(self._summary_lbl)
        hdr.addStretch()
        root.addLayout(hdr)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setStyleSheet(scroll_css() + " QScrollArea { background: transparent; border: none; }")

        self._container = QWidget()
        self._container.setStyleSheet("background: transparent;")
        self._cards_lay = QVBoxLayout(self._container)
        self._cards_lay.setContentsMargins(0, 0, 4, 0)
        self._cards_lay.setSpacing(8)
        self._cards_lay.addStretch()

        self._empty_lbl = QLabel(
            "No parallel sub-agents running.\n"
            "Ask Slighty to search PC parts, compare MCUs, research topics, or build a game — "
            "each request launches an independent parallel sub-agent."
        )
        self._empty_lbl.setWordWrap(True)
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setFont(px_font(10))
        self._empty_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; padding: 18px;")
        self._cards_lay.insertWidget(0, self._empty_lbl)

        self._scroll.setWidget(self._container)
        root.addWidget(self._scroll, stretch=1)

        self._tick = QTimer(self)
        self._tick.setInterval(1200)
        self._tick.timeout.connect(self._refresh_timers)
        self._tick.start()

    def set_tasks(self, tasks: list[dict]) -> None:
        self._tasks = list(tasks or [])
        self._rebuild()

    def _refresh_timers(self) -> None:
        if any(t.get("status") in ("running", "queued") for t in self._tasks):
            self._rebuild()

    def _rebuild(self) -> None:
        while self._cards_lay.count() > 1:
            item = self._cards_lay.takeAt(0)
            w = item.widget()
            if w is not None and w is not self._empty_lbl:
                w.setParent(None)
                w.deleteLater()

        active_n = sum(
            1 for t in self._tasks if t.get("status") in ("running", "queued", "scheduled", "waiting_quota")
        )
        self._summary_lbl.setText(
            f"SUB-AGENT SWARM · {active_n} ACTIVE" if active_n else f"SUB-AGENT SWARM · {len(self._tasks)} RECENT"
        )

        if not self._tasks:
            self._empty_lbl.show()
            self._cards_lay.insertWidget(0, self._empty_lbl)
            return

        self._empty_lbl.hide()
        for idx, t in enumerate(self._tasks[:14]):
            card = _AgentCard(t, self._container)
            card.view_requested.connect(self._on_view)
            card.finish_requested.connect(self._on_finish)
            card.cancel_requested.connect(self._on_cancel)
            self._cards_lay.insertWidget(idx, card)

    def _on_view(self, tid: str) -> None:
        self.view_task.emit(tid)

    def _on_finish(self, tid: str) -> None:
        try:
            from core.swarm import desktop
            eng = desktop.engine()
            if eng:
                eng.cancel(tid, finish=True)
        except Exception:
            pass

    def _on_cancel(self, tid: str) -> None:
        try:
            from core.swarm import desktop
            eng = desktop.engine()
            if eng:
                eng.cancel(tid, finish=False)
        except Exception:
            pass
