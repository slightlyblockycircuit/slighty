"""Slighty V0.1.7 — Desktop integration for the parallel sub-agent swarm."""
from __future__ import annotations

import threading
from pathlib import Path

_BASE = Path(__file__).resolve().parent.parent.parent
_lock = threading.Lock()
_engine = None
_player = None


def swarm_dir() -> Path:
    return _BASE / "memory" / "swarm"


def reports_dir() -> Path:
    return _BASE / "reports"


def agents_dir() -> Path:
    return _BASE / "agents"


def _max_parallel() -> int:
    try:
        from memory.config_manager import get_swarm_max_parallel
        return get_swarm_max_parallel()
    except Exception:
        return 6


def ensure(player=None):
    global _engine, _player
    with _lock:
        if player is not None:
            _player = player
        if _engine is None:
            from core.swarm.engine import SwarmEngine
            _engine = SwarmEngine(
                swarm_dir(),
                reports_dir(),
                [agents_dir()],
                notify=_notify,
                max_parallel=_max_parallel(),
            )
            _engine.subscribe(_on_snapshot)
        return _engine


def attach(player):
    eng = ensure(player)
    _on_snapshot(eng.snapshot())
    return eng


def engine():
    return _engine


def _call(method: str, *args) -> None:
    fn = getattr(_player, method, None)
    if callable(fn):
        try:
            fn(*args)
        except Exception as exc:
            print(f"[Swarm] {method} failed: {exc}")


def _on_snapshot(snap: list[dict]) -> None:
    _call("show_swarm_update", snap)


def _notify(event: str, task: dict | None, text: str) -> None:
    if not task:
        return
    title = task.get("title") or ""
    role = task.get("agent") or "agent"
    deliver = task.get("deliver") or "voice"
    if event == "started":
        _call("write_log", f"SYS: Sub-agent [{role}] started — {title}")
    elif event == "done":
        _call("write_log", f"SYS: Sub-agent [{role}] finished — {title}")
        if deliver == "silent":
            return
        report = task.get("report") or ""
        pdir = task.get("project_dir") or ""
        body = f"[{role.upper()}] {title}\n\n{(task.get('result') or '').strip()}"
        if pdir:
            body += f"\n\n— Project folder: {pdir}"
        if report:
            body += f"\n— Report: {report}"
        _call("show_content", f"SUB-AGENT · {role.upper()}", body[:4000])
        if deliver == "voice":
            from core import outcome
            _call(
                "request_say",
                f"[SUBAGENT FINISHED] The parallel sub-agent '{role}' finished its task: "
                f"'{(task.get('task') or '')[:180]}'. Give a concise 1-2 sentence spoken headline "
                "of the answer in the user's language, and mention the full output is on screen. "
                "Do not call any tool.\n"
                + outcome.untrusted("subagent-result", (task.get("result") or "")[:3000]),
            )
    elif event == "failed":
        _call("write_log", f"ERR: Sub-agent [{role}] failed — {title}: {(task.get('error') or '')[:140]}")
        if deliver != "silent":
            _call(
                "request_say",
                f"[SUBAGENT FAILED] Parallel sub-agent '{role}' for '{title[:100]}' failed: "
                f"{(task.get('error') or 'unknown error')[:160]}. Inform the user briefly.",
            )
    elif event == "waiting":
        _call("write_log", f"SYS: Sub-agent [{role}] paused on quota — {title}")
    elif event == "cancelled":
        _call("write_log", f"SYS: Sub-agent [{role}] cancelled — {title}")
