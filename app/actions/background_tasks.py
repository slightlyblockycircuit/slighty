"""Compatibility wrapper delegating background_tasks to Slighty V0.1.7 SwarmEngine."""
from __future__ import annotations

from actions.subagents import subagents


def background_tasks(parameters: dict, player=None) -> str:
    params = dict(parameters or {})
    if params.get("action") == "start":
        params["action"] = "spawn"
    elif params.get("action") == "agents":
        params["action"] = "roles"
    return subagents(params, player=player)


TOOL = {
    "name": "background_tasks",
    "description": "Alias for subagents: manage long-running background sub-agents.",
    "brief": "Alias for subagents (start/list/status/result/finish/cancel/steer).",
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["start", "list", "status", "result", "finish", "cancel", "steer", "agents"]},
            "task": {"type": "STRING"},
            "agent": {"type": "STRING"},
            "minutes": {"type": "INTEGER"},
            "at": {"type": "STRING"},
            "deliver": {"type": "STRING", "enum": ["voice", "panel", "silent"]},
            "file_path": {"type": "STRING"},
            "task_id": {"type": "STRING"},
            "note": {"type": "STRING"},
        },
        "required": ["action"],
    },
    "handler": background_tasks,
}
