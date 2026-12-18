"""Slighty V0.1.7 — Thread-safe undo history for reversible assistant actions."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

MAX_DEPTH = 10


@dataclass
class _UndoRecord:
    label: str
    fn: Callable[[], str]
    created_at: float = field(default_factory=time.monotonic)


_stack: list[_UndoRecord] = []
_lock = threading.Lock()


def push_undo(label: str, undo_fn: Callable[[], str]) -> None:
    if not callable(undo_fn):
        return
    try:
        with _lock:
            _stack.append(_UndoRecord(label=str(label)[:120], fn=undo_fn))
            if len(_stack) > MAX_DEPTH:
                del _stack[:-MAX_DEPTH]
    except Exception:
        pass


def can_undo() -> bool:
    with _lock:
        return bool(_stack)


def peek() -> str:
    with _lock:
        return _stack[-1].label if _stack else ""


def history() -> list[str]:
    with _lock:
        return [item.label for item in reversed(_stack)]


def undo_last() -> str:
    with _lock:
        item = _stack.pop() if _stack else None
    if item is None:
        return "Nothing to undo yet."
    try:
        detail = item.fn() or ""
    except Exception as exc:
        return f"Could not undo '{item.label}': {exc}"
    return f"Undone: {item.label}." + (f" {detail}" if detail else "")


def clear() -> None:
    with _lock:
        _stack.clear()
