"""Slighty V0.1.7 — OpenCode LLM provider (connects Always-Listening & Swarm to OpenCode)."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from importlib.util import find_spec
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from .base import DEFAULT_CAPS, Field, FunctionCall

_TOOL_JSON_RE = re.compile(r"```(?:json|JSON)?\s*(\{.*?\}|\[.*?\])\s*```", re.S)


def detect_opencode_cli(explicit_cmd: str = "") -> tuple[str, bool]:
    """Locate the OpenCode CLI executable (prefers OpenCode Desktop v2 CLI, then PATH/npm)."""
    explicit = (explicit_cmd or "").strip().strip('"')
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return str(p), True
        found = shutil.which(explicit)
        if found:
            return found, True
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", ""))
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        # OpenCode Desktop v2 bundled/updated CLI exes (newest version folder first)
        cli_root = appdata / "ai.opencode.desktop" / "cli"
        if cli_root.is_dir():
            for d in sorted(cli_root.iterdir(), key=lambda x: x.name, reverse=True):
                exe = d / "opencode-cli.exe"
                if exe.is_file():
                    return str(exe), True
        for cand in (
            local / "Programs" / "ai.opencode.desktop" / "resources" / "opencode-cli.exe",
            appdata / "npm" / "opencode.cmd",
            appdata / "npm" / "opencode.exe",
            local / "pnpm" / "opencode.cmd",
            Path.home() / ".bun" / "bin" / "opencode.exe",
            Path.home() / ".opencode" / "bin" / "opencode.exe",
        ):
            if cand.is_file():
                return str(cand), True
    for name in ("opencode-cli", "opencode", "opencode.cmd", "opencode.exe"):
        found = shutil.which(name)
        if found:
            return found, True
    try:
        from plugins.opencode_bridger import _find_opencode
        cmd, ok = _find_opencode()
        if ok and cmd:
            return cmd, True
    except Exception:
        pass
    return "", False


def list_opencode_models(explicit_cmd: str = "", timeout: float = 10.0) -> list[str]:
    """Query `<opencode> models` and return prioritized model IDs."""
    cmd_exe, found = detect_opencode_cli(explicit_cmd)
    if not found:
        return []
    try:
        kw: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "text": True,
            "timeout": timeout,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if sys.platform == "win32":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run([cmd_exe, "models"], **kw)
        raw = [ln.strip() for ln in (proc.stdout or "").splitlines() if "/" in ln and not ln.strip().startswith("-")]
        if not raw:
            return []
        # Prioritize ready-to-run OpenCode free, Groq, Google, then other models
        preferred_prefixes = ("opencode/", "groq/", "google/")
        head = [m for m in raw if m.startswith(preferred_prefixes)]
        tail = [m for m in raw if not m.startswith(preferred_prefixes)]
        return head + tail
    except Exception:
        return []


def _msg_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text") or ""))
                elif item.get("type") == "image_url":
                    parts.append("[image attached]")
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p)
    return str(content or "")


def _build_prompt(messages: list[dict], tools: Optional[list[dict]] = None) -> str:
    """Format multi-turn conversation + tool schema into one OpenCode prompt."""
    sys_parts: list[str] = []
    hist_parts: list[str] = []
    for m in messages:
        role = str(m.get("role") or "user").lower()
        if role == "system":
            t = _msg_to_text(m.get("content"))
            if t:
                sys_parts.append(t)
        elif role == "user":
            t = _msg_to_text(m.get("content"))
            if t:
                hist_parts.append(f"USER: {t}")
        elif role == "assistant":
            t = _msg_to_text(m.get("content"))
            tcalls = m.get("tool_calls") or []
            if tcalls:
                hist_parts.append(f"ASSISTANT_TOOL_CALLS: {json.dumps(tcalls, ensure_ascii=False)}")
            if t:
                hist_parts.append(f"ASSISTANT: {t}")
        elif role == "tool":
            name = m.get("name") or "tool"
            hist_parts.append(f"TOOL_RESULT[{name}]: {_msg_to_text(m.get('content'))}")

    blocks: list[str] = []
    if sys_parts:
        blocks.append("SYSTEM INSTRUCTIONS:\n" + "\n".join(sys_parts))
    if tools:
        compact_tools = []
        for t in tools:
            fn = t.get("function") if isinstance(t, dict) and t.get("type") == "function" else t
            if isinstance(fn, dict) and fn.get("name"):
                compact_tools.append({
                    "name": fn.get("name"),
                    "description": str(fn.get("description") or "")[:240],
                    "parameters": fn.get("parameters") or {},
                })
        if compact_tools:
            blocks.append(
                "AVAILABLE SLIGHTY TOOLS (invoke ONLY when action/lookup/sub-agent is needed):\n"
                + json.dumps(compact_tools, ensure_ascii=False)
                + "\n\nTOOL CALL PROTOCOL:\n"
                + "If you need to invoke Slighty tools, reply ONLY with a JSON block:\n"
                + '```json\n{"tool_calls": [{"name": "<tool_name>", "arguments": { ... }}]}\n```\n'
                + "Otherwise answer the user directly in plain concise natural language."
            )
    if hist_parts:
        blocks.append("CONVERSATION:\n" + "\n\n".join(hist_parts))
    return "\n\n---\n\n".join(blocks)


def _parse_tool_calls(text: str, allowed_names: set[str]) -> tuple[str, list[FunctionCall]]:
    raw = (text or "").strip()
    if not raw or not allowed_names:
        return raw, []

    candidates: list[str] = [m.group(1) for m in _TOOL_JSON_RE.finditer(raw)]
    if raw.startswith("{") or raw.startswith("["):
        candidates.append(raw)

    calls: list[FunctionCall] = []
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except Exception:
            continue
        items = None
        if isinstance(obj, dict) and isinstance(obj.get("tool_calls"), list):
            items = obj["tool_calls"]
        elif isinstance(obj, dict) and obj.get("name") in allowed_names:
            items = [obj]
        elif isinstance(obj, list):
            items = [x for x in obj if isinstance(x, dict)]
        if not items:
            continue
        for item in items:
            name = str(item.get("name") or "").strip()
            if name not in allowed_names:
                continue
            args = item.get("arguments")
            if args is None:
                args = item.get("args")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {}
            calls.append(
                FunctionCall(
                    id=f"oc_{uuid.uuid4().hex[:8]}",
                    name=name,
                    args=dict(args or {}) if isinstance(args, dict) else {},
                )
            )
        if calls:
            return "", calls
    return raw, []


def _parse_opencode_json_output(raw: str) -> str:
    try:
        from plugins.opencode_bridger import _extract_answer, _stream_events
        events = list(_stream_events(raw))
        answer, err = _extract_answer(events)
        if answer and answer.strip():
            return answer.strip()
        if err:
            raise RuntimeError(str(err))
    except ImportError:
        pass
    # Fallback NDJSON parser
    chunks: list[str] = []
    for line in (raw or "").splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            ev = json.loads(s)
        except Exception:
            continue
        part = ev.get("part") or {}
        if ev.get("type") == "text" and isinstance(part, dict) and part.get("text"):
            chunks.append(str(part["text"]))
        elif ev.get("type") == "error":
            err = ev.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or (err.get("data") or {}).get("message") or str(err)
            else:
                msg = str(err or "OpenCode returned an error")
            raise RuntimeError(str(msg))
    return "\n".join(chunks).strip()


class OpenCodeLLM:
    """Connects Slighty's Always-Listening Orchestrator and Swarm directly to OpenCode."""

    def __init__(self, cfg: dict | None = None):
        cfg = dict(cfg or {})
        self.command = str(cfg.get("command") or "").strip()
        self.server_url = str(cfg.get("server_url") or "").strip().rstrip("/")
        self.model = str(cfg.get("model") or "").strip()
        self.connection = str(cfg.get("connection") or "auto").strip().lower()
        self.caps = {
            **DEFAULT_CAPS,
            "tools": True,
            "tool_format": "openai",
            "max_tools": 16,
            "vision": False,
        }

    def _run_via_http(self, prompt: str, timeout: float) -> str:
        import httpx
        base = self.server_url
        if not base:
            raise RuntimeError("No OpenCode server URL configured.")
        with httpx.Client(timeout=timeout) as cl:
            r_sess = cl.post(f"{base}/session", json={})
            r_sess.raise_for_status()
            sid = r_sess.json().get("id")
            if not sid:
                raise RuntimeError("OpenCode server did not return a session ID.")
            body: dict[str, Any] = {"parts": [{"type": "text", "text": prompt}]}
            if self.model and "/" in self.model:
                prov, mid = self.model.split("/", 1)
                body["model"] = {"providerID": prov, "modelID": mid}
            r_msg = cl.post(f"{base}/session/{sid}/message", json=body)
            r_msg.raise_for_status()
            data = r_msg.json()
            parts = data.get("parts") or []
            text_out = "\n".join(
                str(p.get("text") or "")
                for p in parts
                if isinstance(p, dict) and p.get("type") == "text" and p.get("text")
            ).strip()
            if not text_out:
                text_out = str((data.get("info") or {}).get("error") or "").strip()
                if text_out:
                    raise RuntimeError(text_out)
            return text_out

    def _invoke_cli_once(self, cmd_exe: str, prompt: str, model: str, timeout: float) -> str:
        argv = [cmd_exe, "run"]
        if "opencode-cli" in Path(cmd_exe).name.lower():
            argv.append("--auto")
        argv.extend(["--format", "json"])
        if self.server_url:
            argv.extend(["--attach", self.server_url])
        if model:
            argv.extend(["-m", model])
        argv.append(prompt)

        kw: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "text": True,
            "timeout": timeout,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if sys.platform == "win32":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(argv, **kw)
        out = _parse_opencode_json_output(proc.stdout or "")
        if out:
            return out
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            raise RuntimeError(f"OpenCode failed: {err[:220]}")
        return (proc.stdout or "").strip()

    def _run_via_cli(self, prompt: str, timeout: float) -> str:
        cmd_exe, found = detect_opencode_cli(self.command)
        if not found:
            raise RuntimeError(
                "OpenCode CLI not found on PATH. Install OpenCode or set the executable/server URL in Setup."
            )
        if self.model:
            return self._invoke_cli_once(cmd_exe, prompt, self.model, timeout)

        # No explicit model configured: try OpenCode default first; if OpenCode's
        # default hits an integrator/quota/unstarted-local error, automatically step
        # through available configured models cleanly.
        tried: list[str] = []
        last_err: Exception | None = None
        candidates = [""]
        for pref in (
            "opencode/flint-40b-free",
            "opencode/deepseek-v4.1-flash-free",
            "groq/openai/gpt-oss-20b",
            "google/gemini-3.5-flash-lite",
            "opencode/big-pickle",
        ):
            if pref not in candidates:
                candidates.append(pref)
        for cand in candidates:
            tried.append(cand or "default")
            try:
                return self._invoke_cli_once(cmd_exe, prompt, cand, min(timeout, 35.0 if cand == "" else timeout))
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"OpenCode failed ({', '.join(tried[:3])}): {last_err}")

    def complete(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        timeout: float = 180.0,
        temperature: Optional[float] = None,
    ) -> tuple[str, list[FunctionCall]]:
        prompt = _build_prompt(messages, tools)
        allowed = set()
        for t in (tools or []):
            fn = t.get("function") if isinstance(t, dict) and t.get("type") == "function" else t
            if isinstance(fn, dict) and fn.get("name"):
                allowed.add(str(fn["name"]))

        if self.connection == "server":
            raw = self._run_via_http(prompt, timeout)
        elif self.connection == "cli":
            raw = self._run_via_cli(prompt, timeout)
        else:
            cmd_exe, found = detect_opencode_cli(self.command)
            if self.server_url and not found:
                raw = self._run_via_http(prompt, timeout)
            elif found:
                raw = self._run_via_cli(prompt, timeout)
            elif self.server_url:
                raw = self._run_via_http(prompt, timeout)
            else:
                raise RuntimeError(
                    "OpenCode is not connected: install OpenCode CLI or enter a running OpenCode server URL."
                )

        return _parse_tool_calls(raw, allowed)

    async def chat(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        **kw,
    ) -> AsyncIterator[dict]:
        timeout = float(kw.get("timeout") or 180.0)
        text, calls = await asyncio.to_thread(self.complete, messages, tools, timeout)
        if text:
            yield {"text": text}
        if calls:
            yield {"tool_calls": calls}

    def models(self, timeout: float = 10.0) -> list[str]:
        return list_opencode_models(self.command, timeout=timeout)

    def probe(self, check_vision: bool = False) -> tuple[bool, str]:
        try:
            text, _ = self.complete(
                [{"role": "user", "content": "Reply with the single word: ok"}],
                timeout=30.0,
            )
            return bool(text), (f"Connected ({text[:40]})" if text else "Empty reply from OpenCode.")
        except Exception as exc:
            return False, str(exc)[:140]


def _make(cfg: dict) -> OpenCodeLLM:
    return OpenCodeLLM(cfg)


PROVIDER = {
    "id": "opencode",
    "kind": "llm",
    "label": "OpenCode",
    "hint": "Connect Slighty to OpenCode CLI or OpenCode Server (`opencode serve`)",
    "requires": ("httpx",),
    "install": "httpx",
    "needs": (
        Field(
            "connection",
            "Connection",
            kind="choice",
            choices=("auto", "cli", "server"),
            default="auto",
            hint="Auto uses OpenCode CLI or falls back to Server URL",
        ),
        Field(
            "command",
            "OpenCode executable (optional)",
            kind="text",
            default="",
            required=False,
            hint="Leave blank to auto-detect opencode on PATH",
        ),
        Field(
            "server_url",
            "OpenCode server URL (optional)",
            kind="text",
            default="",
            required=False,
            hint="e.g. http://127.0.0.1:4096 when running `opencode serve`",
        ),
        Field(
            "model",
            "Model override (optional)",
            kind="choice",
            choices=(
                "opencode/flint-40b-free",
                "opencode/deepseek-v4.1-flash-free",
                "groq/openai/gpt-oss-20b",
                "google/gemini-3.5-flash-lite",
                "opencode/big-pickle",
            ),
            default="",
            required=False,
            hint="Auto-fetched from OpenCode; blank uses OpenCode default / fallback",
        ),
    ),
    "caps": {"tools": True, "tool_format": "openai"},
    "factory": _make,
}


def choices_for(field_key: str) -> tuple:
    if field_key == "model":
        return (
            "opencode/flint-40b-free",
            "opencode/deepseek-v4.1-flash-free",
            "groq/openai/gpt-oss-20b",
            "google/gemini-3.5-flash-lite",
            "opencode/big-pickle",
        )
    return ()


def available() -> bool:
    return all(find_spec(m) is not None for m in PROVIDER["requires"])
