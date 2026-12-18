"""Timers, reminders and alarms that survive a restart.

Every scheduled promise SLIGHTY makes — "remind me in 5 minutes to turn off
the tap", "wake me up at 6" — lands here as one small record:

    {"id": 3, "due": <epoch seconds>, "created": <epoch seconds>,
     "label": "turn off the tap", "wake": false, "duration": 300}

The store owns persistence only: it knows nothing about the live session,
the scheduler or the microphone. When the process restarts the records are
still on disk, so a wake-up alarm set at midnight still fires after a crash
at 2 (the scheduler fires overdue entries on startup).
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path


def _store_path() -> Path:
    return Path.home() / ".jarvis" / "timers.json"


class TimerStore:
    """A tiny thread-safe on-disk list of scheduled prompts."""

    def __init__(self, path: Path | None = None):
        self._path = Path(path) if path is not None else _store_path()
        self._lock = threading.Lock()
        self._items: list[dict] = []
        self._next_id = 1
        # Event-driven scheduling: the scheduler sleeps exactly as long as it
        # needs to, and any mutation wakes it so the wait can be recomputed.
        self._changed = threading.Event()
        self._load()

    # ── persistence ──────────────────────────────────────────────────────────
    def _load(self) -> None:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            items = data.get("items", [])
            self._items = [it for it in items if isinstance(it, dict) and "due" in it]
            self._next_id = int(data.get("next_id", 1))
        except Exception:
            self._items = []
            self._next_id = 1

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps({"next_id": self._next_id, "items": self._items},
                           indent=2),
                encoding="utf-8")
        except Exception:
            # A failed write must never take the caller down: the in-memory
            # list still works, only restart-survival is lost.
            pass

    # ── operations ───────────────────────────────────────────────────────────
    def add(self, due: float, label: str, wake: bool = False,
            duration: float | None = None) -> dict:
        """Schedule one entry and return it."""
        entry = {
            "id": self._next_id,
            "due": float(due),
            "created": time.time(),
            "label": str(label or "").strip(),
            "wake": bool(wake),
            "duration": float(duration) if duration else None,
        }
        with self._lock:
            self._items.append(entry)
            self._next_id += 1
            self._save()
        self._changed.set()
        return entry

    def pop_due(self, now: float | None = None) -> list[dict]:
        """Remove and return every entry whose time has come, oldest first."""
        now = time.time() if now is None else now
        with self._lock:
            due = [it for it in self._items if float(it["due"]) <= now]
            if due:
                due_ids = {it["id"] for it in due}
                self._items = [it for it in self._items
                               if it["id"] not in due_ids]
                self._save()
        return sorted(due, key=lambda it: it["due"])

    def list_all(self) -> list[dict]:
        """Pending entries, soonest first."""
        with self._lock:
            return sorted(self._items, key=lambda it: it["due"])

    def remove(self, entry_id: int) -> bool:
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if it["id"] != entry_id]
            changed = len(self._items) != before
            if changed:
                self._save()
            return changed

    def remove_matching(self, keyword: str) -> dict | None:
        """Drop the pending entry whose label contains the keyword; else the
        most recent one. Returns the removed entry or None."""
        keyword = str(keyword or "").strip().lower()
        with self._lock:
            target = None
            if keyword:
                for it in self._items:
                    if keyword in it["label"].lower():
                        target = it
                        break
            if target is None and self._items:
                target = max(self._items, key=lambda it: it["created"])
            if target is not None:
                self._items = [it for it in self._items
                               if it["id"] != target["id"]]
                self._save()
            return target

    def next_due(self) -> float | None:
        """Epoch time of the soonest pending entry, or None."""
        with self._lock:
            return min((it["due"] for it in self._items), default=None)

    def wait_changed(self, timeout: float) -> None:
        """Block until something changes or `timeout` passes.

        This is what replaces clock-polling: the scheduler sleeps exactly
        until the next timer is due, and adding or cancelling a timer wakes
        it immediately to recompute the sleep.
        """
        self._changed.wait(timeout)
        self._changed.clear()

    def clear(self) -> int:
        with self._lock:
            n = len(self._items)
            self._items = []
            self._save()
        self._changed.set()
        return n

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
