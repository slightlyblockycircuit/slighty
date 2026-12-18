"""Slighty V0.1.7 — Tool execution & sandboxing for parallel sub-agents."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from core import outcome
from core.swarm import web_tools

_WEB_TOOLS = {"parallel_search", "parallel_fetch", "search_web", "web_search", "fetch_page"}
_CODER_TOOLS = {"write_project_file", "read_project_file", "list_project_files", "run_project_cmd"}
KNOWN_TOOLS = (
    "parallel_search",
    "parallel_fetch",
    "search_web",
    "web_search",
    "fetch_page",
    "notes",
    "write_file",
    "file_processor",
    "recall_memory",
    "write_project_file",
    "read_project_file",
    "list_project_files",
    "run_project_cmd",
)
_MAX_WRITE = 2_000_000

_DECLARATIONS = {
    "parallel_search": {
        "name": "parallel_search",
        "description": (
            "Run 2 to 8 web searches AT THE SAME TIME in parallel. Use this first when "
            "researching prices, hardware specs, benchmarks, MCUs, or comparing options."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "queries": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "List of distinct search queries to run concurrently (2-8).",
                },
                "max_results": {"type": "INTEGER", "description": "Results per query (3-10, default 6)."},
                "news": {"type": "BOOLEAN"},
            },
            "required": ["queries"],
        },
    },
    "parallel_fetch": {
        "name": "parallel_fetch",
        "description": (
            "Open and read up to 6 web pages AT THE SAME TIME in parallel. Use after searching "
            "to inspect full specs, prices, or articles concurrently."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "urls": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "List of public http(s) URLs to fetch simultaneously (1-6).",
                },
                "max_chars": {"type": "INTEGER", "description": "Chars per page (2000-20000, default 9000)."},
            },
            "required": ["urls"],
        },
    },
    "search_web": {
        "name": "search_web",
        "description": "Search the web for a single query (title, URL, snippet).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING"},
                "max_results": {"type": "INTEGER"},
                "news": {"type": "BOOLEAN"},
            },
            "required": ["query"],
        },
    },
    "fetch_page": {
        "name": "fetch_page",
        "description": "Read a single public http(s) web page or PDF in full.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "url": {"type": "STRING"},
                "max_chars": {"type": "INTEGER"},
            },
            "required": ["url"],
        },
    },
    "notes": {
        "name": "notes",
        "description": "Persistent working notes for this sub-agent. action='add' records text; action='read' retrieves all notes.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "enum": ["add", "read"]},
                "text": {"type": "STRING"},
            },
            "required": ["action"],
        },
    },
    "write_file": {
        "name": "write_file",
        "description": "Save an output file (CSV, Markdown, JSON, etc.) in this task's output folder.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING"},
                "content": {"type": "STRING"},
            },
            "required": ["path", "content"],
        },
    },
    "recall_memory": {
        "name": "recall_memory",
        "description": "Search stored personal facts about the user (empty query lists all).",
        "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}},
    },
    "write_project_file": {
        "name": "write_project_file",
        "description": "Create or overwrite a source file inside the assigned project folder (relative path).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Relative path like main.py or game/maze.py"},
                "content": {"type": "STRING", "description": "Complete file contents."},
            },
            "required": ["path", "content"],
        },
    },
    "read_project_file": {
        "name": "read_project_file",
        "description": "Read a source file inside the assigned project folder.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"path": {"type": "STRING"}},
            "required": ["path"],
        },
    },
    "list_project_files": {
        "name": "list_project_files",
        "description": "List all files currently in the assigned project folder.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    "run_project_cmd": {
        "name": "run_project_cmd",
        "description": (
            "Run a short command inside the project folder to verify syntax, install a package, "
            "or run a headless/timed test (e.g. 'python -m py_compile main.py' or 'python main.py')."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "command": {"type": "STRING"},
                "timeout": {"type": "INTEGER", "description": "Seconds (3-30, default 12)."},
            },
            "required": ["command"],
        },
    },
}


def _safe_join(root: Path, rel: str) -> Path:
    root = root.resolve()
    given = Path(str(rel or ""))
    target = (given if given.is_absolute() else root / given).resolve()
    if target != root and root not in target.parents:
        raise PermissionError(f"path escapes sandbox: {rel!r}")
    return target


def default_projects_dir() -> Path:
    try:
        from memory.config_manager import load_api_keys
        raw = (load_api_keys().get("opencode_projects_dir") or "").strip()
        if raw:
            p = Path(raw).expanduser()
            return p if p.is_absolute() else (Path.home() / p)
    except Exception:
        pass
    return Path.home() / "Desktop" / "slight works"


def slugify_project(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", (text or "project").strip()).strip("_")
    return clean[:36] or "slighty_project"


class SwarmToolbox:
    def __init__(self, workdir: Path, wanted: list[str], *, project_dir: Path | None = None, log=print):
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.project_dir = Path(project_dir) if project_dir else None
        if self.project_dir is not None:
            self.project_dir.mkdir(parents=True, exist_ok=True)
        self._log = log
        self._lock = threading.RLock()
        self._borrowed: dict = {}
        self.on_page = None

        names = [n for n in dict.fromkeys(wanted) if n in KNOWN_TOOLS]
        if _WEB_TOOLS & set(names) and "recall_memory" in names:
            names.remove("recall_memory")
        if self.project_dir is None:
            names = [n for n in names if n not in _CODER_TOOLS]
        self.names = names

    @property
    def has_web(self) -> bool:
        return bool(_WEB_TOOLS & set(self.names))

    def _action(self, name: str) -> dict:
        with self._lock:
            if name not in self._borrowed:
                import importlib
                tool = getattr(importlib.import_module(f"actions.{name}"), "TOOL", None)
                if not (isinstance(tool, dict) and callable(tool.get("handler"))):
                    raise RuntimeError(f"actions/{name}.py has no usable TOOL")
                self._borrowed[name] = tool
            return self._borrowed[name]

    def declarations(self) -> list[dict]:
        out = []
        for name in self.names:
            if name in _DECLARATIONS:
                out.append(dict(_DECLARATIONS[name]))
                continue
            try:
                tool = self._action(name)
                out.append({
                    "name": name,
                    "description": tool["description"],
                    "parameters": tool["parameters"],
                })
            except Exception as exc:
                self._log(f"[SwarmTools] {name} unavailable: {exc}")
        return out

    def execute(self, name: str, args: dict) -> str:
        args = dict(args or {})
        if name not in self.names:
            return outcome.failed(name, "tool not enabled for this sub-agent")
        try:
            if name == "parallel_search":
                return web_tools.parallel_search(
                    args.get("queries") or [],
                    max_results=int(args.get("max_results") or 6),
                    news=bool(args.get("news", False)),
                )
            if name == "parallel_fetch":
                return web_tools.parallel_fetch(
                    args.get("urls") or [],
                    max_chars=int(args.get("max_chars") or 9_000),
                    on_page=self.on_page,
                )
            if name == "search_web":
                return web_tools.search_single(
                    str(args.get("query") or ""),
                    max_results=int(args.get("max_results") or 8),
                    news=bool(args.get("news", False)),
                )
            if name == "fetch_page":
                url = str(args.get("url") or "").strip()
                try:
                    doc = web_tools.fetch_document(url)
                except (web_tools.Refused, web_tools.FetchError) as exc:
                    return outcome.failed("fetch_page", str(exc), url=url)
                if self.on_page is not None:
                    try:
                        self.on_page(url, doc)
                    except Exception:
                        pass
                return web_tools.format_page(doc, int(args.get("max_chars") or 12_000))
            if name == "notes":
                return self._notes(args)
            if name == "write_file":
                return self._write(args)
            if name == "recall_memory":
                from memory.memory_manager import search_memory
                return search_memory(str(args.get("query") or ""), limit=8)
            if name == "write_project_file":
                return self._write_project(args)
            if name == "read_project_file":
                return self._read_project(args)
            if name == "list_project_files":
                return self._list_project()
            if name == "run_project_cmd":
                return self._run_project_cmd(args)

            from core.action_loader import _call_handler
            if name == "file_processor":
                if str(args.get("action") or "").lower() in ("run", "test"):
                    return outcome.failed(name, "running code is restricted to coder sub-agents")
                if not args.get("file_path"):
                    return outcome.failed(name, "file_path is required")
                args["file_path"] = str(_safe_join(self.workdir, args["file_path"]))
            res = str(_call_handler(self._action(name)["handler"], args, {}) or "Done.")
            if "<<<UNTRUSTED" not in res and name in ("file_processor", "web_search"):
                res = outcome.untrusted("file" if name == "file_processor" else "web", res)
            return res
        except Exception as exc:
            return outcome.failed(name, f"{type(exc).__name__}: {exc}")

    def _notes(self, args: dict) -> str:
        path = self.workdir / "notes.md"
        with self._lock:
            if str(args.get("action") or "read").lower() == "add":
                text = " ".join(str(args.get("text") or "").split())
                if not text:
                    return outcome.failed("notes", "text required")
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(f"- [{time.strftime('%H:%M:%S')}] {text}\n")
                return outcome.done("notes", added=True)
            if not path.exists():
                return "No notes recorded yet."
            return path.read_text(encoding="utf-8")[-60_000:]

    def _write(self, args: dict) -> str:
        content = str(args.get("content") or "")
        if len(content.encode("utf-8")) > _MAX_WRITE:
            return outcome.failed("write_file", "exceeds 2 MB limit")
        target = _safe_join(self.workdir / "files", str(args.get("path") or "").strip() or "output.txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return outcome.done("write_file", saved=str(target), bytes=target.stat().st_size)

    def _write_project(self, args: dict) -> str:
        assert self.project_dir is not None
        rel = str(args.get("path") or "").strip()
        if not rel:
            return outcome.failed("write_project_file", "path is required")
        content = str(args.get("content") or "")
        if len(content.encode("utf-8")) > _MAX_WRITE:
            return outcome.failed("write_project_file", "file exceeds 2 MB")
        target = _safe_join(self.project_dir, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return outcome.done("write_project_file", path=str(target), bytes=target.stat().st_size)

    def _read_project(self, args: dict) -> str:
        assert self.project_dir is not None
        rel = str(args.get("path") or "").strip()
        target = _safe_join(self.project_dir, rel)
        if not target.is_file():
            return outcome.failed("read_project_file", "file not found", path=rel)
        return target.read_text(encoding="utf-8", errors="replace")[:40_000]

    def _list_project(self) -> str:
        assert self.project_dir is not None
        files = [
            str(p.relative_to(self.project_dir))
            for p in sorted(self.project_dir.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts
        ]
        return "\n".join(files) if files else "(empty project directory)"

    def _run_project_cmd(self, args: dict) -> str:
        assert self.project_dir is not None
        cmd = str(args.get("command") or "").strip()
        if not cmd:
            return outcome.failed("run_project_cmd", "command is required")
        timeout = max(3, min(30, int(args.get("timeout") or 12)))
        parts = cmd.split()
        if parts[0].lower() in ("python", "python3", "py"):
            parts[0] = sys.executable
        elif parts[0].lower() == "pip":
            parts = [sys.executable, "-m", "pip"] + parts[1:]

        kw: dict = {
            "cwd": str(self.project_dir),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": timeout,
            "env": {**os.environ, "SDL_VIDEODRIVER": os.environ.get("SDL_VIDEODRIVER", "dummy")},
        }
        if sys.platform == "win32":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            res = subprocess.run(parts, **kw)
            out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
            return f"exit_code={res.returncode}\n{out[:6000]}" if out else f"exit_code={res.returncode}"
        except subprocess.TimeoutExpired as exc:
            out = ((exc.stdout or "") + "\n" + (exc.stderr or "")).strip()
            return f"timed_out_after={timeout}s (GUI/loop apps stay alive until timeout — check stderr)\n{out[:4000]}"
        except Exception as exc:
            return outcome.failed("run_project_cmd", str(exc))
