"""Slighty V0.1.7 — Vendor-neutral tool-calling LLM router for sub-agents."""
from __future__ import annotations

import base64
import json
import time


class NoModelAvailable(RuntimeError):
    def __init__(self, message: str, transient: bool = False):
        super().__init__(message)
        self.transient = transient


_NET_HINTS = (
    "connecterror", "connection", "timed out", "timeout", "getaddrinfo",
    "temporarily", "network", "unreachable", "reset by peer",
)


def _is_network(msg: str) -> bool:
    low = msg.lower()
    return any(h in low for h in _NET_HINTS)


def to_gemini_contents(turns: list, signatures: bool = True) -> list:
    from google.genai import types

    out = []
    for t in turns:
        role = t.get("role")
        if role == "user":
            out.append(types.Content(role="user", parts=[types.Part(text=t.get("text") or "")]))
        elif role == "model":
            parts = [types.Part(text=t["text"])] if t.get("text") else []
            for c in t.get("calls") or []:
                kw = {"function_call": types.FunctionCall(name=c["name"], args=c.get("args") or {})}
                if signatures and c.get("sig"):
                    kw["thought_signature"] = base64.b64decode(c["sig"])
                parts.append(types.Part(**kw))
            if parts:
                out.append(types.Content(role="model", parts=parts))
        elif role == "tool":
            out.append(
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_function_response(name=r["name"], response={"result": r["result"]})
                        for r in t.get("results") or []
                    ],
                )
            )
    return out


def to_openai_messages(turns: list, system: str) -> list:
    msgs = [{"role": "system", "content": system}]
    for t in turns:
        role = t.get("role")
        if role == "user":
            msgs.append({"role": "user", "content": t.get("text") or ""})
        elif role == "model":
            m: dict = {"role": "assistant", "content": t.get("text") or None}
            if t.get("calls"):
                m["tool_calls"] = [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": json.dumps(c.get("args") or {})},
                    }
                    for c in t["calls"]
                ]
            msgs.append(m)
        elif role == "tool":
            for r in t.get("results") or []:
                msgs.append({
                    "role": "tool",
                    "tool_call_id": r["id"],
                    "name": r["name"],
                    "content": str(r["result"]),
                })
    return msgs


def _ask_gemini(model: str, system: str, turns: list, decls) -> dict:
    from google.genai import types
    from core import gemini

    cfg: dict = {
        "system_instruction": system,
        "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
    }
    if decls:
        cfg["tools"] = [{"function_declarations": decls}]
    cl = gemini.client(timeout_ms=120_000)
    try:
        resp = cl.models.generate_content(
            model=model,
            contents=to_gemini_contents(turns),
            config=types.GenerateContentConfig(**cfg),
        )
    except Exception as exc:
        if "signature" not in str(exc).lower():
            raise
        resp = cl.models.generate_content(
            model=model,
            contents=to_gemini_contents(turns, signatures=False),
            config=types.GenerateContentConfig(**cfg),
        )
    cand = (resp.candidates or [None])[0]
    text, calls = [], []
    for part in (getattr(getattr(cand, "content", None), "parts", None) or []):
        if getattr(part, "thought", False):
            continue
        fc = getattr(part, "function_call", None)
        if fc is not None and fc.name:
            sig = getattr(part, "thought_signature", None)
            calls.append({
                "id": fc.id or f"call_{len(calls)}_{int(time.time() * 1000)}",
                "name": fc.name,
                "args": dict(fc.args or {}),
                "sig": base64.b64encode(sig).decode("ascii") if sig else "",
            })
        elif getattr(part, "text", None):
            text.append(part.text)
    if not text and not calls:
        raise RuntimeError(f"empty reply ({getattr(cand, 'finish_reason', 'no candidate')})")
    return {"text": "".join(text).strip(), "calls": calls}


def _ask_provider(model: str, system: str, turns: list, decls) -> dict:
    from core import gemini
    from memory.config_manager import get_provider_config
    from providers import registry, schema

    pid = model[len(gemini.PROVIDER_PREFIX):]
    llm = registry.build(pid, get_provider_config(pid))
    text, calls = llm.complete(
        to_openai_messages(turns, system),
        tools=schema.to_openai(decls) if decls else None,
        timeout=120,
    )
    return {
        "text": (text or "").strip(),
        "calls": [
            {"id": c.id or f"call_{i}", "name": c.name, "args": dict(c.args or {}), "sig": ""}
            for i, c in enumerate(calls or [])
        ],
    }


def ask(system: str, turns: list, decls: list | None) -> dict:
    from core import gemini
    from core.action_loader import strip_meta

    decls = strip_meta(decls) if decls else None
    rungs: list = []
    if gemini.api_key():
        ladder = [
            m for m in gemini._LADDERS[gemini.SMART]
            if m != gemini.LIVE and not m.startswith(gemini.PROVIDER_PREFIX)
        ]
        rungs = gemini.usable_rungs(ladder)
    prov = list(gemini._provider_rungs(gemini.SMART))
    rungs = (prov + rungs) if (prov and gemini._provider_first()) else (rungs + prov)
    if not rungs:
        raise NoModelAvailable("no Gemini key and no local/API provider configured", transient=False)

    errors, transient = [], False
    for model in rungs:
        try:
            if model.startswith(gemini.PROVIDER_PREFIX):
                return _ask_provider(model, system, turns, decls)
            return _ask_gemini(model, system, turns, decls)
        except Exception as exc:
            msg = str(exc)
            errors.append(f"{model}: {msg[:100]}")
            if gemini.is_quota_error(msg):
                gemini._cool(model)
                transient = True
            elif gemini.is_gone_error(msg):
                gemini._cool(model, gemini._GONE_SECONDS)
            elif gemini.is_unavailable_error(msg):
                gemini._cool(model, gemini._UNAVAILABLE_SECONDS)
                transient = True
            elif _is_network(msg):
                transient = True
            print(f"[SwarmModel] {model} failed: {msg[:140]}")
    raise NoModelAvailable("no model answered — " + "; ".join(errors[-3:]), transient=transient)
