"""Slighty V0.1.7 — Voice Lock & personal speaker training overlay."""
from __future__ import annotations

import threading

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from core.voice_auth import TRAINING_PHRASES, get_authenticator, record_clip
from gui.style import btn_css, px_font
from gui.theme import C
from gui.widgets import HoloPanel
from memory.config_manager import (
    get_input_device,
    get_voice_lock_enabled,
    get_voice_lock_sensitivity,
    save_voice_lock_enabled,
    save_voice_lock_sensitivity,
)


class VoiceLockOverlay(HoloPanel):
    """Separate option panel to train Slighty on the owner's voice and toggle Voice Lock."""

    closed = pyqtSignal()
    lock_changed = pyqtSignal(bool)
    _OW, _OH = 480, 540

    _level_sig = pyqtSignal(float)
    _step_done_sig = pyqtSignal(int, object)
    _test_done_sig = pyqtSignal(object)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._OW, self._OH)

    def __init__(self, parent=None):
        super().__init__("VOICE LOCK", "SPEAKER AUTH", parent=parent, pad=12)
        self.setFixedSize(self._OW, self._OH)
        self._auth = get_authenticator()
        self._samples: list[bytes] = []
        self._busy = False
        self._sens = get_voice_lock_sensitivity()

        self._level_sig.connect(self._on_level, Qt.ConnectionType.QueuedConnection)
        self._step_done_sig.connect(self._on_sample_done, Qt.ConnectionType.QueuedConnection)
        self._test_done_sig.connect(self._on_test_done, Qt.ConnectionType.QueuedConnection)

        lay = self.body
        lay.setSpacing(6)

        desc = QLabel(
            "Train Slighty on your voice so it ignores other speakers, background chatter, or TV audio. "
            "Voice Lock runs 100% locally on your CPU."
        )
        desc.setWordWrap(True)
        desc.setFont(px_font(10))
        desc.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        lay.addWidget(desc)

        # Master toggle
        self._toggle_btn = QPushButton()
        self._toggle_btn.setFixedHeight(34)
        self._toggle_btn.setFont(px_font(11, QFont.Weight.Bold, spacing=1.2))
        self._toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_btn.clicked.connect(self._toggle_lock)
        lay.addWidget(self._toggle_btn)

        # Profile status
        self._status_lbl = QLabel()
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setFont(px_font(10, QFont.Weight.DemiBold))
        self._status_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(self._status_lbl)

        # Sensitivity selector
        sens_row = QHBoxLayout()
        sens_lbl = QLabel("MATCH STRICTNESS:")
        sens_lbl.setFont(px_font(9, QFont.Weight.Bold))
        sens_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        sens_row.addWidget(sens_lbl)
        self._sens_btns: dict[str, QPushButton] = {}
        for mode in ("relaxed", "balanced", "strict"):
            b = QPushButton(mode.upper())
            b.setFixedHeight(26)
            b.setFont(px_font(9, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, m=mode: self._set_sensitivity(m))
            sens_row.addWidget(b)
            self._sens_btns[mode] = b
        lay.addLayout(sens_row)

        # Phrase box for guided enrollment
        self._phrase_lbl = QLabel()
        self._phrase_lbl.setWordWrap(True)
        self._phrase_lbl.setMinimumHeight(52)
        self._phrase_lbl.setFont(px_font(11, QFont.Weight.DemiBold))
        self._phrase_lbl.setStyleSheet(
            f"color: {C.WHITE}; background: {C.PRI_GHO}; "
            f"border: 1px solid {C.BORDER_B}; border-radius: 8px; padding: 8px;"
        )
        lay.addWidget(self._phrase_lbl)

        # Live mic meter
        self._meter = QProgressBar()
        self._meter.setRange(0, 100)
        self._meter.setValue(0)
        self._meter.setTextVisible(False)
        self._meter.setFixedHeight(10)
        self._meter.setStyleSheet(
            f"QProgressBar {{ background: {C.BAR_BG}; border: 1px solid {C.BORDER}; border-radius: 5px; }}"
            f"QProgressBar::chunk {{ background: {C.GREEN}; border-radius: 4px; }}"
        )
        lay.addWidget(self._meter)

        self._feedback_lbl = QLabel("Press RECORD SAMPLE and read the phrase aloud (3.5s each).")
        self._feedback_lbl.setWordWrap(True)
        self._feedback_lbl.setFont(px_font(10))
        self._feedback_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addWidget(self._feedback_lbl)

        # Enrollment action row
        rec_row = QHBoxLayout()
        self._rec_btn = QPushButton("🎙  RECORD SAMPLE 1/4")
        self._rec_btn.setFixedHeight(34)
        self._rec_btn.setFont(px_font(10, QFont.Weight.Bold))
        self._rec_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rec_btn.setStyleSheet(btn_css("primary"))
        self._rec_btn.clicked.connect(self._record_next)
        rec_row.addWidget(self._rec_btn, stretch=1)

        self._save_btn = QPushButton("✓  SAVE VOICEPRINT")
        self._save_btn.setFixedHeight(34)
        self._save_btn.setFont(px_font(10, QFont.Weight.Bold))
        self._save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._save_btn.setStyleSheet(btn_css("on"))
        self._save_btn.clicked.connect(self._save_profile)
        self._save_btn.setEnabled(False)
        rec_row.addWidget(self._save_btn)
        lay.addLayout(rec_row)

        # Test & Reset row
        util_row = QHBoxLayout()
        self._test_btn = QPushButton("🔊  TEST MY VOICE (2.5s)")
        self._test_btn.setFixedHeight(30)
        self._test_btn.setFont(px_font(10, QFont.Weight.Bold))
        self._test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._test_btn.setStyleSheet(btn_css("choice"))
        self._test_btn.clicked.connect(self._test_voice)
        util_row.addWidget(self._test_btn, stretch=1)

        self._clear_btn = QPushButton("✕  CLEAR PROFILE")
        self._clear_btn.setFixedHeight(30)
        self._clear_btn.setFont(px_font(10, QFont.Weight.Bold))
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_btn.setStyleSheet(btn_css("off"))
        self._clear_btn.clicked.connect(self._clear_profile)
        util_row.addWidget(self._clear_btn)
        lay.addLayout(util_row)

        lay.addStretch(1)

        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(32)
        close_btn.setFont(px_font(10, QFont.Weight.Bold))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(btn_css("dim"))
        close_btn.clicked.connect(self._do_close)
        lay.addWidget(close_btn)

        self._refresh_ui()

    def _resolve_mic(self):
        try:
            from core import audio_devices
            return audio_devices.resolve(get_input_device(), "input")
        except Exception:
            return None

    def _refresh_ui(self) -> None:
        st = self._auth.status()
        locked = get_voice_lock_enabled()
        if locked and not st["trained"]:
            save_voice_lock_enabled(False)
            locked = False

        self._toggle_btn.setText(
            "🔒  VOICE LOCK: ON (ONLY MY VOICE)" if locked else "🔓  VOICE LOCK: OFF (ANYONE)"
        )
        self._toggle_btn.setStyleSheet(btn_css("on" if locked else "off"))
        self._toggle_btn.setEnabled(st["trained"] or locked)

        if st["trained"]:
            self._status_lbl.setText(
                f"Enrolled: {st['sample_count']} samples · {st['consistency']:.0%} consistency · {st['created_at']}"
            )
            self._test_btn.setEnabled(not self._busy)
            self._clear_btn.setEnabled(not self._busy)
        else:
            self._status_lbl.setText("No voiceprint trained yet. Record 2-4 samples below.")
            self._test_btn.setEnabled(False)
            self._clear_btn.setEnabled(False)

        for mode, btn in self._sens_btns.items():
            btn.setStyleSheet(btn_css("on" if self._sens == mode else "dim"))

        idx = len(self._samples)
        if idx < len(TRAINING_PHRASES):
            self._phrase_lbl.setText(f"Sample {idx + 1}/{len(TRAINING_PHRASES)}:\n“{TRAINING_PHRASES[idx]}”")
            self._rec_btn.setText(f"🎙  RECORD SAMPLE {idx + 1}/{len(TRAINING_PHRASES)}")
            self._rec_btn.setEnabled(not self._busy)
        else:
            self._phrase_lbl.setText("All 4 samples captured! Click SAVE VOICEPRINT.")
            self._rec_btn.setText("↻  RE-RECORD")
            self._rec_btn.setEnabled(not self._busy)
        self._save_btn.setEnabled(len(self._samples) >= 2 and not self._busy)

    def _toggle_lock(self) -> None:
        want = not get_voice_lock_enabled()
        if want and not self._auth.is_trained():
            self._feedback_lbl.setText("Train your voiceprint first before enabling Voice Lock.")
            return
        save_voice_lock_enabled(want)
        self.lock_changed.emit(want)
        self._refresh_ui()

    def _set_sensitivity(self, mode: str) -> None:
        self._sens = mode
        save_voice_lock_sensitivity(mode)
        self._refresh_ui()

    def _on_level(self, lvl: float) -> None:
        from gui.qt_safe import is_alive
        if is_alive(self):
            self._meter.setValue(int(max(0.0, min(1.0, lvl)) * 100))

    def _record_next(self) -> None:
        if self._busy:
            return
        if len(self._samples) >= len(TRAINING_PHRASES):
            self._samples.clear()
        idx = len(self._samples)
        self._busy = True
        self._feedback_lbl.setText(f"Listening for sample {idx + 1}... speak clearly now.")
        self._refresh_ui()

        def _worker():
            from gui.qt_safe import is_alive
            try:
                pcm = record_clip(
                    3.5,
                    device=self._resolve_mic(),
                    level_cb=lambda lv: self._level_sig.emit(lv) if is_alive(self) else None,
                )
                if is_alive(self):
                    self._step_done_sig.emit(idx, pcm)
            except Exception as exc:
                self._step_done_sig.emit(idx, exc)

        threading.Thread(target=_worker, daemon=True, name="voice-enroll-rec").start()

    def _on_sample_done(self, idx: int, payload) -> None:
        self._busy = False
        self._meter.setValue(0)
        if isinstance(payload, Exception) or not payload:
            self._feedback_lbl.setText(f"Recording error: {payload or 'no audio captured'}")
        else:
            from core.voice_auth import extract_embedding
            emb, dur = extract_embedding(payload)
            if emb is None:
                self._feedback_lbl.setText(
                    f"Too quiet ({dur:.1f}s speech detected). Speak a bit louder and try sample {idx + 1} again."
                )
            else:
                self._samples.append(payload)
                self._feedback_lbl.setText(
                    f"Captured sample {len(self._samples)} ({dur:.1f}s speech)."
                    + (" You can save now or record more." if len(self._samples) >= 2 else "")
                )
        self._refresh_ui()

    def _save_profile(self) -> None:
        if len(self._samples) < 2:
            return
        ok, msg, _meta = self._auth.enroll_pcm_samples(self._samples)
        self._feedback_lbl.setText(msg)
        if ok:
            save_voice_lock_enabled(True)
            self.lock_changed.emit(True)
            self._samples.clear()
        self._refresh_ui()

    def _test_voice(self) -> None:
        if self._busy or not self._auth.is_trained():
            return
        self._busy = True
        self._feedback_lbl.setText("Speak for 2.5 seconds to test Voice Lock...")
        self._refresh_ui()

        def _worker():
            try:
                pcm = record_clip(2.5, device=self._resolve_mic(), level_cb=lambda lv: self._level_sig.emit(lv))
                res = self._auth.verify(pcm, sensitivity=self._sens)
                self._test_done_sig.emit(res)
            except Exception as exc:
                self._test_done_sig.emit(exc)

        threading.Thread(target=_worker, daemon=True, name="voice-test").start()

    def _on_test_done(self, res) -> None:
        self._busy = False
        self._meter.setValue(0)
        if isinstance(res, Exception):
            self._feedback_lbl.setText(f"Test failed: {res}")
        else:
            badge = "AUTHORIZED" if res.allowed else "REJECTED"
            self._feedback_lbl.setText(
                f"Test result: {badge} ({res.score:.0%} match, threshold {res.threshold:.0%})"
            )
        self._refresh_ui()

    def _clear_profile(self) -> None:
        self._auth.clear_profile()
        self._samples.clear()
        save_voice_lock_enabled(False)
        self.lock_changed.emit(False)
        self._feedback_lbl.setText("Voice profile cleared. Voice Lock turned OFF.")
        self._refresh_ui()

    def _do_close(self) -> None:
        self.hide()
        self.closed.emit()
