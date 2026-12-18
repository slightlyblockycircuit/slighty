"""Slighty V0.1.7 — Atomic disk store for parallel sub-agent tasks & checkpoints."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
import time
from pathlib import Path

MAX_EVENTS = 160
MAX_FINISHED_KEEP = 120


def new_agent_id() -> str:
    return f"sa_{time.strftime('%H%M%S')}_{secrets.token_hex(2)}"


def atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.04 * (attempt + 1))


def safe_read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


class SwarmStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tasks: dict[str, dict] = {}
        for path in self.root.glob("*.json"):
            if path.name.endswith(".turns.json"):
                continue
            doc = safe_read_json(path, None)
            if isinstance(doc, dict) and doc.get("id"):
                self._tasks[doc["id"]] = doc

    def _meta_path(self, tid: str) -> Path:
        return self.root / f"{tid}.json"

    def workdir(self, tid: str) -> Path:
        return self.root / tid

    def create(self, doc: dict) -> dict:
        with self._lock:
            self._tasks[doc["id"]] = doc
            atomic_write_json(self._meta_path(doc["id"]), doc)
            self._prune()
            return json.loads(json.dumps(doc))

    def get(self, tid: str) -> dict | None:
        with self._lock:
            doc = self._tasks.get(str(tid or ""))
            return json.loads(json.dumps(doc)) if doc else None

    def mutate(self, tid: str, fn) -> dict | None:
        with self._lock:
            doc = self._tasks.get(tid)
            if doc is None:
                return None
            fn(doc)
            events = doc.get("events") or []
            if len(events) > MAX_EVENTS:
                doc["events"] = events[-MAX_EVENTS:]
            atomic_write_json(self._meta_path(tid), doc)
            return json.loads(json.dumps(doc))

    def update(self, tid: str, **fields) -> dict | None:
        return self.mutate(tid, lambda d: d.update(fields))

    def all(self) -> list[dict]:
        with self._lock:
            return sorted(
                (json.loads(json.dumps(d)) for d in self._tasks.values()),
                key=lambda d: d.get("created", 0.0),
            )

    def _turns_path(self, tid: str, key: str = "") -> Path:
        return self.root / (f"{tid}.{key}.turns.json" if key else f"{tid}.turns.json")

    def load_turns(self, tid: str, key: str = "") -> list:
        data = safe_read_json(self._turns_path(tid, key), [])
        return data if isinstance(data, list) else []

    def save_turns(self, tid: str, turns: list, key: str = "") -> None:
        atomic_write_json(self._turns_path(tid, key), turns)

    def _prune(self) -> None:
        done_list = sorted(
            (d for d in self._tasks.values() if d.get("status") in ("done", "failed", "cancelled")),
            key=lambda d: d.get("created", 0.0),
        )
        for d in done_list[:-MAX_FINISHED_KEEP]:
            tid = d["id"]
            self._tasks.pop(tid, None)
            for p in [self._meta_path(tid)] + list(self.root.glob(f"{tid}.*turns.json")):
                try:
                    p.unlink()
                except OSError:
                    pass
            shutil.rmtree(self.workdir(tid), ignore_errors=True)
