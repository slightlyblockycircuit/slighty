"""Slighty V0.1.7 — Thread-safe UI bridge (Overlay + Engine Hub)."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from gui import hud as _gui_hud
from gui import metrics as _gui_metrics
from gui import overlays as _gui_overlays
from gui import providers_panel as _gui_providers_panel
from gui import theme as _gui_theme
from gui import widgets as _gui_widgets
from gui import window as _gui_window
from gui.window import MainWindow

for _mod in (
    _gui_theme,
    _gui_metrics,
    _gui_hud,
    _gui_widgets,
    _gui_overlays,
    _gui_providers_panel,
    _gui_window,
):
    for _name, _value in vars(_mod).items():
        if not _name.startswith("__") and _name not in globals():
            globals()[_name] = _value
del _mod, _name, _value


class _RootShim:
    def __init__(self, app: QApplication):
        self._app = app

    def mainloop(self):
        self._app.exec()

    def protocol(self, *_):
        pass


def _auto_ui_scale() -> float:
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes
        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        hdc = user32.GetDC(0)
        try:
            physical_h = gdi32.GetDeviceCaps(hdc, 117)
        finally:
            user32.ReleaseDC(0, hdc)
        percent = ctypes.windll.shcore.GetScaleFactorForDevice(0) or 100
        logical_h = physical_h * 100.0 / percent
    except Exception:
        return 1.0
    return max(1.0, min(2.0, round(logical_h / 900.0 * 20) / 20))


def _apply_ui_scale() -> None:
    if QApplication.instance() is not None or os.environ.get("QT_SCALE_FACTOR"):
        return
    try:
        from memory.config_manager import get_ui_scale
        scale = get_ui_scale() or _auto_ui_scale()
    except Exception:
        scale = _auto_ui_scale()
    if abs(scale - 1.0) > 0.01:
        os.environ["QT_SCALE_FACTOR"] = f"{scale:.2f}"


class SlightyUI:
    def __init__(self, face_path: str = "face.png", size=None):
        _apply_ui_scale()
        self._app = QApplication.instance() or QApplication(sys.argv)
        self._app.setStyle("Fusion")
        self._win = MainWindow(face_path)
        self.root = _RootShim(self._app)

        from gui.overlay import OverlayWindow
        self._overlay = OverlayWindow(engine=self._win)
        self._win._overlay_instance = self._overlay
        try:
            from gui.theme import _read_full_config
            configured_name = _read_full_config().get("assistant_name", "SLIGHTY") or "SLIGHTY"
            self._overlay.set_identity(configured_name)
        except Exception:
            try:
                self._overlay.set_identity("SLIGHTY")
            except Exception:
                pass

        self._overlay.text_submitted.connect(self._on_overlay_text)
        self._overlay.mute_toggled.connect(self._on_overlay_mute)
        self._overlay.interrupt_requested.connect(self._on_overlay_interrupt)
        self._overlay.file_dropped.connect(self._on_overlay_file)
        self._overlay.quit_requested.connect(self._win._confirm_quit)

        try:
            from core.win_mouse_hook import install_global_click_guard
            ok = install_global_click_guard(
                self._overlay.point_over_core_global,
                self._overlay.restore_input,
            )
            print(f"[Slighty] Click-through guard: {'on' if ok else 'unavailable'}")
        except Exception:
            pass

        if self._win._ready:
            self._win.hide()
        else:
            self._win.show()
        self._overlay.show()

        self._ui_sync = QTimer()
        self._ui_sync.setInterval(400)
        self._ui_sync.timeout.connect(self._sync_overlay)
        self._ui_sync.start()

    def _on_overlay_text(self, text: str) -> None:
        cb = self._win.on_text_command
        if callable(cb):
            cb(text)

    def _on_overlay_mute(self, muted: bool) -> None:
        if bool(muted) != bool(self._win._muted):
            self._win._toggle_mute()

    def _on_overlay_interrupt(self) -> None:
        cb = self._win.on_interrupt
        if callable(cb):
            cb()

    def _on_overlay_file(self, path: str) -> None:
        try:
            self._win._drop_zone._set_file(path)
        except Exception:
            pass
        self.write_log(f"SYS: File loaded — {Path(path).name}")
        self._overlay.expand()

    def _sync_overlay(self) -> None:
        try:
            if self._win._ready and self._win.isVisible() and not self.video_is_playing():
                self._win.hide()
            self._overlay.set_muted(self._win._muted)
            vl = False
            try:
                from core.voice_auth import get_authenticator
                from memory.config_manager import get_voice_lock_enabled
                vl = get_voice_lock_enabled() and get_authenticator().is_trained()
            except Exception:
                pass
            hud = getattr(self._win, "hud", None)
            if hud is not None:
                self._overlay.set_activity_indicators(
                    getattr(hud, "cam_active", False),
                    getattr(hud, "screen_active", False),
                    voice_lock=vl,
                )
        except Exception:
            pass

    def show_swarm_update(self, snap: list[dict]) -> None:
        try:
            self._win._swarm_sig.emit(list(snap or []))
        except Exception:
            pass
        try:
            self._overlay.show_swarm_update(list(snap or []))
        except Exception:
            pass

    def stream_transcript(self, role: str, text: str, final: bool = False) -> None:
        try:
            self._overlay.stream_chat(role, text, final)
        except Exception:
            pass

    @property
    def muted(self) -> bool:
        return self._win._muted

    @muted.setter
    def muted(self, v: bool):
        if v != self._win._muted:
            self._win._toggle_mute()
        try:
            self._overlay.set_muted(self._win._muted)
        except Exception:
            pass

    @property
    def current_file(self) -> str | None:
        return self._win._drop_zone.current_file()

    @property
    def on_text_command(self):
        return self._win.on_text_command

    @on_text_command.setter
    def on_text_command(self, cb):
        self._win.on_text_command = cb

    @property
    def on_remote_clicked(self):
        return self._win.on_remote_clicked

    @on_remote_clicked.setter
    def on_remote_clicked(self, cb):
        self._win.on_remote_clicked = cb

    @property
    def on_interrupt(self):
        return self._win.on_interrupt

    @on_interrupt.setter
    def on_interrupt(self, cb):
        self._win.on_interrupt = cb

    @property
    def on_voice_change(self):
        return self._win.on_voice_change

    @on_voice_change.setter
    def on_voice_change(self, cb):
        self._win.on_voice_change = cb

    @property
    def on_audio_device_change(self):
        return self._win.on_audio_device_change

    @on_audio_device_change.setter
    def on_audio_device_change(self, cb):
        self._win.on_audio_device_change = cb

    def show_confirm(self, title: str, detail: str) -> None:
        self._win._confirm_sig.emit(str(title)[:120], str(detail)[:300])

    def hide_confirm(self) -> None:
        self._win._confirm_hide_sig.emit()

    @property
    def get_plugins(self):
        return self._win.get_plugins

    @get_plugins.setter
    def get_plugins(self, cb):
        self._win.get_plugins = cb

    @property
    def get_plugin_settings(self):
        return self._win.get_plugin_settings

    @get_plugin_settings.setter
    def get_plugin_settings(self, cb):
        self._win.get_plugin_settings = cb

    @property
    def on_wake_toggle(self):
        return self._win.on_wake_toggle

    @on_wake_toggle.setter
    def on_wake_toggle(self, cb):
        self._win.on_wake_toggle = cb

    @property
    def on_wake_manual(self):
        return self._win.on_wake_manual

    @on_wake_manual.setter
    def on_wake_manual(self, cb):
        self._win.on_wake_manual = cb

    @property
    def wake_get_state(self):
        return self._win.wake_get_state

    @wake_get_state.setter
    def wake_get_state(self, cb):
        self._win.wake_get_state = cb

    def set_audio_level(self, level: float) -> None:
        try:
            self._win.hud.set_audio_level(level)
        except Exception:
            pass
        try:
            self._overlay.set_audio_level(level)
        except Exception:
            pass

    def glance(self, dx: float, dy: float, hold: float = 1.1) -> None:
        pass

    @property
    def ptt_hold(self):
        return self._win.ptt_hold

    @ptt_hold.setter
    def ptt_hold(self, cb):
        self._win.ptt_hold = cb

    @property
    def on_push_to_talk(self):
        return self._win.on_push_to_talk

    @on_push_to_talk.setter
    def on_push_to_talk(self, cb):
        self._win.on_push_to_talk = cb

    def push_visemes(self, frames, hop: float, at: float) -> None:
        try:
            self._win.hud.push_visemes(frames, hop, at)
        except Exception:
            pass
        try:
            self._overlay.push_visemes(frames, hop, at)
        except Exception:
            pass

    def notify_phone_connected(self) -> None:
        self._win.notify_phone_connected()

    def set_state(self, state: str):
        self._win._state_sig.emit(state)
        try:
            self._overlay.set_state(state)
        except Exception:
            pass

    def write_log(self, text: str):
        try:
            print(text, flush=True)
        except Exception:
            pass
        try:
            self._win._log_sig.emit(text)
        except Exception:
            pass
        try:
            self._overlay.write_log(text)
        except Exception:
            pass

    def wait_for_api_key(self):
        while not self._win._ready:
            time.sleep(0.1)

    def show_content(self, title: str, text: str):
        self._win._content_sig.emit(title[:48], text[:4000])

    def show_code_job(self, job: dict) -> None:
        self._win._codejob_sig.emit(dict(job))

    def show_quiz(self, topic: str, questions, grade=None) -> None:
        self._win._quiz_sig.emit(str(topic or ""), list(questions or []), grade)

    def hide_quiz(self) -> None:
        self._win._quiz_hide_sig.emit()

    def show_review(self, title: str, summary: str, findings, unclear=None) -> None:
        self._win._review_sig.emit(str(title or ""), str(summary or ""), list(findings or []), list(unclear or []))

    def prompt_reconfig(self):
        self._win._ready = False
        self._win._reconfig_sig.emit()

    def show_camera_frame(self, img_bytes: bytes):
        self._win._camera_sig.emit(img_bytes)

    def show_video(self, source: str, title: str = "", muted: bool = True, audio_source: str = "") -> None:
        try:
            if not self._win.isVisible():
                self._win.show()
            self._win.raise_()
        except Exception:
            pass
        self._win._video_open_sig.emit(str(source or ""), str(title or ""), bool(muted), str(audio_source or ""))

    def show_image(self, path: str, title: str = "") -> None:
        self._win._image_open_sig.emit(str(path or ""), str(title or ""))

    def show_update_available(self, info) -> None:
        self._overlay.show_update_available(info)

    def stop_video(self) -> None:
        self._win._video_close_sig.emit()

    def set_video_muted(self, muted: bool) -> None:
        self._win._video_mute_sig.emit(bool(muted))

    def video_is_playing(self) -> bool:
        return bool(self._win.video_is_playing())

    def seek_video(self, seconds: float, relative: bool = True) -> None:
        self._win._video_seek_sig.emit(float(seconds), bool(relative))

    def pause_video(self, paused: bool = True) -> None:
        self._win._video_pause_sig.emit(bool(paused))

    def video_state(self) -> dict:
        try:
            return dict(self._win.video_state())
        except Exception:
            return {}

    def start_camera_stream(self) -> None:
        self._win.start_camera_stream()

    def stop_camera_stream(self) -> None:
        self._win.stop_camera_stream()

    @property
    def assistant_name(self) -> str:
        return self._win._assistant_name

    def start_speaking(self):
        self.set_state("SPEAKING")

    def stop_speaking(self):
        if not self.muted:
            self.set_state("LISTENING")


# Compatibility alias for any plugin/action inspecting JarvisUI
JarvisUI = SlightyUI
