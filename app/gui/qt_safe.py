"""Slighty V0.1.9 — Safe Qt widget lifecycle helpers to prevent deleted-object crashes."""
from __future__ import annotations

from PyQt6 import sip


def is_alive(obj) -> bool:
    """Return True if a PyQt6 QObject wrapper still backs a live C++ instance."""
    if obj is None:
        return False
    try:
        return not sip.isdeleted(obj)
    except Exception:
        return False


def safe_hide(obj) -> None:
    if is_alive(obj):
        try:
            obj.hide()
        except RuntimeError:
            pass
