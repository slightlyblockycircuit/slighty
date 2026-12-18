"""Windows low-level mouse guard for the floating core.

Why this exists: a click-through Qt window receives NO mouse events, so it
cannot hear the very click that would undo click-through. This hook watches
for Ctrl+right-click over the core and restores the overlay. It is installed
on the Qt GUI thread, so callbacks run where Qt can safely act on them.
"""
from __future__ import annotations

import sys
import ctypes
from ctypes import wintypes

_installed = False
_state: dict = {}


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", _POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


_HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_int,
                               wintypes.WPARAM, wintypes.LPARAM)
_WM_LBUTTONDOWN = 0x0201
_WM_RBUTTONDOWN = 0x0204
_WH_MOUSE_LL = 14
_VK_CONTROL = 0x11


def install_global_click_guard(point_test, on_hit) -> bool:
    """Watch Ctrl+click over the core and call on_hit(). Safe no-op off Windows."""
    global _installed
    if sys.platform != "win32" or _installed:
        return False
    user32 = ctypes.windll.user32
    _state["test"], _state["hit"] = point_test, on_hit
    _state["proc"] = None

    def _proc(n_code, w_param, l_param):
        try:
            if n_code == 0 and w_param in (_WM_LBUTTONDOWN, _WM_RBUTTONDOWN):
                if _state.get("test"):
                    info = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                    ctrl = bool(user32.GetAsyncKeyState(_VK_CONTROL) & 0x8000)
                    if ctrl and _state["test"](info.pt.x, info.pt.y):
                        # Run on the Qt thread — this callback is already on it,
                        # but defer so Qt processes it outside the hook itself.
                        from PyQt6.QtCore import QTimer
                        QTimer.singleShot(0, _state["hit"])
                        return 1      # swallow the restoring click
        except Exception:
            pass
        return user32.CallNextHookEx(_state.get("hook") or 0, n_code,
                                     w_param, l_param)

    try:
        user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.CallNextHookEx.argtypes = [
            wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        cb = _HOOKPROC(_proc)
        hook = user32.SetWindowsHookExW(_WH_MOUSE_LL, cb, None, 0)
        if not hook:
            return False
        _state["proc"], _state["hook"] = cb, hook
        _installed = True
        import atexit
        atexit.register(uninstall_global_click_guard)
        return True
    except Exception:
        return False


def uninstall_global_click_guard() -> None:
    global _installed
    if not _installed:
        return
    try:
        ctypes.windll.user32.UnhookWindowsHookEx(_state.get("hook") or 0)
    except Exception:
        pass
    _state.clear()
    _installed = False
