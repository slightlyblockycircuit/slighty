"""Slighty V0.1.7 — Parallel sub-agent spawner & swarm controller tool."""
from __future__ import annotations

import time
from datetime import datetime, timedelta


def _parse_at(at: str) -> float:
    text = str(at or "").strip()
    now = datetime.now()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            pass
    try:
        hm = datetime.strptime(text, "%H:%M")
    except ValueError:
        raise ValueError("'at' must be 'YYYY-MM-DD HH:MM' or 'HH:MM'") from None
    when = now.replace(hour=hm.hour, minute=hm.minute, second=0, microsecond=0)
    if when <= now:
        when += timedelta(days=1)
    return when.timestamp()


def _fmt_row(t: dict) -> str:
    mins = f"{t['used']['seconds'] / 60:.1f}/{t['budget']['minutes']}m"
    return f"{t['id']} [{t['status']}] {t['agent']} · {t['title']} · {mins}"


def subagents(parameters: dict, player=None) -> str:
    from core import outcome
    from core.swarm import ACTIVE_STATUSES, desktop

    eng = desktop.ensure(player)
    a = dict(parameters or {})
    action = str(a.get("action") or "spawn").strip().lower()

    if action == "spawn_parallel":
        items = a.get("tasks") or []
        if not isinstance(items, list) or not items:
            return outcome.failed("subagents", "spawn_parallel requires a non-empty 'tasks' array")
        specs = []
        for it in items:
            if not isinstance(it, dict) or not str(it.get("task") or "").strip():
                continue
            specs.append({
                "task": str(it["task"]).strip(),
                "agent": str(it.get("agent") or "search").strip(),
                "title": str(it.get("title") or "").strip(),
                "project_name": str(it.get("project_name") or "").strip(),
                "minutes": it.get("minutes"),
                "deliver": it.get("deliver") or "voice",
            })
        if not specs:
            return outcome.failed("subagents", "no valid tasks in spawn_parallel")
        created = eng.start_batch(specs, origin="voice")
        ids = ", ".join(f"{t['id']}({t['agent']})" for t in created)
        return outcome.started(
            "subagents",
            count=len(created),
            ids=ids,
            note="All sub-agents launched in parallel. Continue listening to the user; results announce as each completes.",
        )

    if action in ("spawn", "start"):
        task = str(a.get("task") or "").strip()
        if not task:
            return outcome.failed("subagents", "spawn requires 'task'")
        not_before = 0.0
        if a.get("at"):
            try:
                not_before = _parse_at(a["at"])
            except ValueError as exc:
                return outcome.failed("subagents", str(exc))
        files = [a["file_path"]] if a.get("file_path") else None
        try:
            t = eng.start(
                task,
                agent=a.get("agent") or "search",
                minutes=a.get("minutes"),
                deliver=a.get("deliver") or "voice",
                not_before=not_before,
                files=files,
                title=str(a.get("title") or ""),
                project_name=str(a.get("project_name") or ""),
                project_dir=str(a.get("project_dir") or ""),
            )
        except ValueError as exc:
            return outcome.failed("subagents", str(exc))
        starts = time.strftime("%Y-%m-%d %H:%M", time.localtime(not_before)) if not_before else "now"
        return outcome.started(
            "subagents",
            task_id=t["id"],
            agent=t["agent"],
            starts=starts,
            active_now=eng.active_count(),
            note="Running in parallel in the background. Keep listening to the user.",
        )

    if action == "roles":
        return "\n".join(
            f"{p.name}: {p.description} (default {p.minutes} min)"
            for p in eng.agents(reload=True).values()
        )

    if action == "list":
        rows = [_fmt_row(t) for t in eng.list(15)]
        return "\n".join(rows) if rows else "No sub-agents have run yet."

    tid = str(a.get("task_id") or "").strip()
    tasks = eng.list(50)
    if tid:
        task = eng.get(tid)
    else:
        pool = tasks if action == "result" else [t for t in tasks if t["status"] in ACTIVE_STATUSES]
        task = pool[0] if pool else None
    if task is None:
        return outcome.failed("subagents", "no matching sub-agent found")

    if action == "status":
        recent = [e["text"] for e in (task.get("events") or []) if e["kind"] in ("progress", "tool")][-4:]
        return outcome.done(
            "subagents",
            task_id=task["id"],
            status=task["status"],
            agent=task["agent"],
            title=task["title"],
            rounds=f"{task['used']['rounds']}/{task['budget']['rounds']}",
            recent=" | ".join(recent) or None,
            error=task.get("error") or None,
        )

    if action == "result":
        if task["status"] != "done":
            return outcome.done("subagents", task_id=task["id"], status=task["status"], note="still running")
        return (
            outcome.done(
                "subagents",
                task_id=task["id"],
                project_dir=task.get("project_dir") or None,
                report=task.get("report") or None,
            )
            + "\n"
            + outcome.untrusted("subagent-result", (task.get("result") or "")[:12_000])
        )

    if action == "finish":
        ok = eng.cancel(task["id"], finish=True)
        return outcome.started("subagents", task_id=task["id"], note="wrapping up now") if ok else outcome.failed("subagents", "not active")

    if action == "cancel":
        ok = eng.cancel(task["id"], finish=False)
        return outcome.done("subagents", task_id=task["id"], cancelled=True) if ok else outcome.failed("subagents", "not active")

    if action == "steer":
        ok = eng.steer(task["id"], a.get("note") or "")
        return outcome.done("subagents", task_id=task["id"], steered=True) if ok else outcome.failed("subagents", "needs active task and note")

    return outcome.failed("subagents", f"unknown action {action!r}")


TOOL = {
    "name": "subagents",
    "description": (
        "Spawn and manage parallel background sub-agents while you keep listening to the user. "
        "USE THIS IMMEDIATELY whenever a user asks for: (1) finding/comparing products, PC parts, MCUs, "
        "specs, prices, or multi-source research (agent='search' for fast parallel web search & fetch, "
        "or agent='researcher' for deep cited reports), (2) building/coding a script, game, or app "
        "(agent='coder'), (3) analyzing files (agent='analyst'). "
        "Returns IMMEDIATELY so you can keep listening to the user's next command! "
        "Actions: 'spawn' (start one sub-agent), 'spawn_parallel' (start several sub-agents in one call via tasks=[{task, agent, title, project_name}]), "
        "'list', 'status', 'result', 'steer' (send note to running sub-agent), 'finish', 'cancel', 'roles'."
    ),
    "brief": "Spawn/manage parallel sub-agents (search, researcher, coder, analyst, general) without blocking.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["spawn", "spawn_parallel", "list", "status", "result", "finish", "cancel", "steer", "roles"],
            },
            "task": {"type": "STRING", "description": "Full self-contained instruction for the sub-agent."},
            "agent": {
                "type": "STRING",
                "description": "search | researcher | coder | analyst | general",
            },
            "project_name": {"type": "STRING", "description": "For coder: folder name under Desktop/slight works."},
            "title": {"type": "STRING", "description": "Short 3-6 word label for the Swarm panel."},
            "minutes": {"type": "INTEGER"},
            "at": {"type": "STRING"},
            "deliver": {"type": "STRING", "enum": ["voice", "panel", "silent"]},
            "file_path": {"type": "STRING"},
            "task_id": {"type": "STRING"},
            "note": {"type": "STRING"},
            "tasks": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "task": {"type": "STRING"},
                        "agent": {"type": "STRING"},
                        "title": {"type": "STRING"},
                        "project_name": {"type": "STRING"},
                    },
                },
                "description": "For spawn_parallel: list of parallel sub-agent jobs to launch together.",
            },
        },
        "required": ["action"],
    },
    "handler": subagents,
}
