"""Slighty V0.1.7 — OS desktop automation capability detection."""
from __future__ import annotations

import os
import platform
import shutil
from dataclasses import dataclass, field


@dataclass
class Support:
    os_name: str
    can_control_input: bool = True
    can_capture_screen: bool = True
    can_focus_windows: bool = True
    notes: list[str] = field(default_factory=list)

    @property
    def fully_capable(self) -> bool:
        return self.can_control_input and self.can_capture_screen and self.can_focus_windows


def _linux_session() -> str:
    session = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if session in ("wayland", "x11"):
        return session
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return ""


def detect() -> Support:
    system = platform.system()
    if system == "Windows":
        return Support(os_name="Windows")
    if system == "Darwin":
        s = Support(os_name="macOS")
        s.notes.append(
            "macOS requires Accessibility and Screen Recording permissions in "
            "System Settings > Privacy & Security for input and screen tools."
        )
        return s
    session = _linux_session()
    s = Support(os_name="Linux")
    if not session:
        s.can_control_input = s.can_capture_screen = s.can_focus_windows = False
        s.notes.append("No graphical display session found; GUI input and capture are disabled.")
        return s
    if session == "wayland":
        s.can_control_input = s.can_capture_screen = s.can_focus_windows = False
        s.notes.append("Wayland session detected; synthetic input and full screen capture are restricted by the compositor.")
        return s
    if not (shutil.which("xdotool") or shutil.which("wmctrl")):
        s.can_focus_windows = False
        s.notes.append("Install xdotool or wmctrl to raise existing application windows.")
    return s


def describe_for_model(support: Support) -> list[str]:
    lines: list[str] = []
    if not support.can_control_input:
        lines.append("- Input control (mouse/keyboard) is unavailable on this display session.")
    if not support.can_capture_screen:
        lines.append("- Screen capture is unavailable on this display session.")
    if not support.can_focus_windows and support.can_control_input:
        lines.append("- Raising existing windows is unavailable; opening an app may start a new window.")
    return lines


def describe_for_user(support: Support) -> list[str]:
    return [f"SYS: {note}" for note in support.notes]
