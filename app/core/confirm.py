"""Slighty V0.1.7 — Confirmation gate for irreversible system actions."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

TIMEOUT_SECONDS = 90.0


@dataclass
class _PendingConfirmation:
    key: str
    title: str
    detail: str
    callback: Callable[[], str]
    created_at: float


_lock = threading.Lock()
_pending: Optional[_PendingConfirmation] = None
_ui_show: Optional[Callable[[str, str], None]] = None
_ui_hide: Optional[Callable[[], None]] = None
_ui_log: Optional[Callable[[str], None]] = None


def bind(show, hide, log=None) -> None:
    global _ui_show, _ui_hide, _ui_log
    _ui_show, _ui_hide, _ui_log = show, hide, log


def _emit_log(msg: str) -> None:
    if _ui_log:
        try:
            _ui_log(msg)
        except Exception:
            pass


def request(key: str, title: str, detail: str, run: Callable[[], str]) -> str:
    global _pending
    if _ui_show is None:
        return f"Cannot confirm '{title}' right now because the UI is unavailable."
    with _lock:
        _pending = _PendingConfirmation(
            key=key, title=title, detail=detail, callback=run, created_at=time.monotonic()
        )
    try:
        _ui_show(title, detail)
    except Exception as exc:
        with _lock:
            _pending = None
        return f"Confirmation prompt failed: {exc}. Nothing was executed."
    _emit_log(f"SYS: Awaiting confirmation — {title}")
    return (
        f"[CONFIRMATION_PENDING] Confirmation shown for: {title}. "
        f"Tell the user briefly to confirm on screen before proceeding."
    )


def resolve(accepted: bool) -> None:
    global _pending
    with _lock:
        item, _pending = _pending, None
    if _ui_hide:
        try:
            _ui_hide()
        except Exception:
            pass
    if item is None:
        return
    if time.monotonic() - item.created_at > TIMEOUT_SECONDS:
        _emit_log(f"SYS: Confirmation expired — {item.title}")
        return
    if not accepted:
        _emit_log(f"SYS: Cancelled — {item.title}")
        return

    def _run():
        try:
            res = item.callback() or "Done."
            _emit_log(f"SYS: Confirmed — {item.title}. {res}")
        except Exception as exc:
            _emit_log(f"ERR: {item.title} failed — {exc}")

    threading.Thread(target=_run, daemon=True, name=f"slighty-confirm-{item.key}").start()


def pending_title() -> str:
    with _lock:
        if _pending is None or (time.monotonic() - _pending.created_at > TIMEOUT_SECONDS):
            return ""
        return _pending.title
