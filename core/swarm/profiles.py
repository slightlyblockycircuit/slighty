"""Slighty V0.1.7 — Sub-agent role profiles (Markdown + built-in defaults)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
MODES = ("", "agent", "research", "coder")


@dataclass
class AgentProfile:
    name: str
    title: str = ""
    description: str = ""
    tools: list[str] = field(default_factory=list)
    minutes: int = 10
    rounds: int = 40
    instructions: str = ""
    file: str = ""
    mode: str = ""


BUILTIN_PROFILES: dict[str, AgentProfile] = {
    "search": AgentProfile(
        name="search",
        title="Parallel Search Agent",
        description="Fast multi-query parallel web search & comparison (products, specs, prices, MCUs, news).",
        tools=["parallel_search", "parallel_fetch", "search_web", "fetch_page", "notes", "write_file"],
        minutes=5,
        rounds=20,
        mode="",
        instructions=(
            "You are a fast parallel search specialist. Use parallel_search on your first turn "
            "with 3-6 distinct search queries at once to cover angles (specs, prices, reviews, benchmarks), "
            "then call parallel_fetch on the top 2-4 URLs simultaneously to verify exact numbers and prices. "
            "Lead with a crisp, concrete recommendation and exact specs/prices/links."
        ),
    ),
    "researcher": AgentProfile(
        name="researcher",
        title="Deep Research Agent",
        description="Thorough multi-angle parallel research with quote-checked findings and cited report.",
        tools=["parallel_search", "parallel_fetch", "search_web", "fetch_page", "file_processor"],
        minutes=10,
        rounds=120,
        mode="research",
        instructions=(
            "You are a rigorous parallel researcher. Break complex questions into sub-questions, "
            "investigate them concurrently, open primary pages with parallel_fetch/fetch_page, "
            "verify quotes against full text, and synthesize a clear cited report."
        ),
    ),
    "coder": AgentProfile(
        name="coder",
        title="Coding Sub-Agent",
        description="Builds, tests, and runs software projects (games, scripts, apps) in Desktop\\slight works.",
        tools=["write_project_file", "read_project_file", "list_project_files", "run_project_cmd", "parallel_search"],
        minutes=15,
        rounds=35,
        mode="coder",
        instructions=(
            "You are an autonomous software builder. Design clean, complete, runnable code with zero "
            "placeholders or TODOs. Write files into your assigned project directory, verify imports "
            "and syntax by running tests/smoke checks via run_project_cmd, fix any errors, and return "
            "a concise summary with the project path and how to run it."
        ),
    ),
    "analyst": AgentProfile(
        name="analyst",
        title="File & Data Analyst",
        description="Reads and analyzes attached files, documents, logs, spreadsheets, and code.",
        tools=["file_processor", "notes", "write_file", "recall_memory"],
        minutes=10,
        rounds=30,
        mode="",
        instructions=(
            "Analyze the provided files thoroughly, cross-check figures, keep working notes, and "
            "produce a structured summary or output file."
        ),
    ),
    "general": AgentProfile(
        name="general",
        title="General Sub-Agent",
        description="Flexible autonomous worker for multi-step tasks.",
        tools=["parallel_search", "parallel_fetch", "search_web", "fetch_page", "notes", "write_file", "file_processor"],
        minutes=10,
        rounds=35,
        mode="",
        instructions=(
            "Break the task into parallel steps where possible. Call multiple tools or parallel_search "
            "together when gathering information, record key findings, and write a clear final answer."
        ),
    ),
}

FALLBACK = BUILTIN_PROFILES["general"]


def parse_profile(text: str, file: str = "") -> AgentProfile:
    text = text.lstrip("\ufeff")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if not m:
        raise ValueError("missing --- metadata header")
    head, body = m.group(1), m.group(2).strip()
    meta: dict[str, str] = {}
    for line in head.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        k, sep, v = line.partition(":")
        if not sep:
            raise ValueError(f"invalid header line: {line.strip()!r}")
        meta[k.strip().lower()] = v.strip()

    name = meta.get("name", "").lower()
    if not _NAME_RE.match(name):
        raise ValueError("name must be 2-32 lowercase chars [a-z0-9_-]")
    tools = [t.strip() for t in re.split(r"[,\s]+", meta.get("tools", "")) if t.strip()]
    if not tools:
        raise ValueError("tools list cannot be empty")
    if not body:
        raise ValueError("instructions body cannot be empty")
    mode = meta.get("mode", "").lower()
    if mode not in MODES:
        raise ValueError(f"invalid mode {mode!r}")

    def _int(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(meta.get(key, default))))
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be an integer") from None

    return AgentProfile(
        name=name,
        title=meta.get("title") or name.title(),
        description=meta.get("description", ""),
        tools=tools,
        minutes=_int("minutes", 10, 1, 720),
        rounds=_int("rounds", 40, 1, 500),
        instructions=body,
        file=file,
        mode="" if mode == "agent" else mode,
    )


def load_profiles(dirs, log=print) -> dict[str, AgentProfile]:
    out = dict(BUILTIN_PROFILES)
    for d in dirs or ():
        d = Path(d)
        if not d.is_dir():
            continue
        for path in sorted(d.glob("*.md")):
            if path.name.startswith(("_", ".")) or path.name.lower() == "readme.md":
                continue
            try:
                prof = parse_profile(path.read_text(encoding="utf-8"), path.name)
                out[prof.name] = prof
            except Exception as exc:
                log(f"[Swarm] skipped profile {path.name}: {exc}")
    return out
