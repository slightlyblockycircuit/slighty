"""Slighty V0.1.7 — Structured tool outcome formatting and untrusted-content fencing."""
from __future__ import annotations

import re
from typing import Any

DONE = "done"
UNVERIFIED = "unverified"
FAILED = "failed"
ASK = "ask"
STARTED = "started"

_UNTRUSTED_RE = re.compile(r"<<<UNTRUSTED[^>]*>>>\n?(.*?)\n?<<<END UNTRUSTED>>>", re.S)


def _fmt(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    txt = str(val).replace('"', "'").replace("\n", " ").strip()
    return f'"{txt}"' if (" " in txt or not txt) else txt


def _build(status: str, action: str, facts: dict[str, Any]) -> str:
    parts = [f"status={status}", f"action={action}"]
    for k, v in facts.items():
        if v is not None:
            parts.append(f"{k}={_fmt(v)}")
    return " ".join(parts)


def done(action: str, /, **facts: Any) -> str:
    return _build(DONE, action, facts)


def unverified(action: str, reason: str, /, **facts: Any) -> str:
    return _build(UNVERIFIED, action, {**facts, "reason": reason}) + (
        " -- NOT confirmed. Inform the user this action was requested but could not be verified."
    )


def failed(action: str, reason: str, /, **facts: Any) -> str:
    return _build(FAILED, action, {**facts, "reason": reason})


def ask(action: str, question: str, /, **facts: Any) -> str:
    return _build(ASK, action, {**facts, "question": question})


def started(action: str, /, **facts: Any) -> str:
    return _build(STARTED, action, facts)


def untrusted(source: str, text: str) -> str:
    clean = str(text or "").replace("<<<END UNTRUSTED>>>", "[end-marker]")
    clean = clean.replace("<<<UNTRUSTED", "[start-marker]")
    src = re.sub(r"[^a-zA-Z0-9_-]", "", str(source or "external")) or "external"
    return f"<<<UNTRUSTED source={src}>>>\n{clean}\n<<<END UNTRUSTED>>>"


def unwrap(text: str) -> str:
    s = str(text or "")
    m = _UNTRUSTED_RE.search(s)
    return m.group(1).strip() if m else s.strip()
