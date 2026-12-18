"""
opencode bridger — separate JARVIS plugin (standalone).

Routes JARVIS's coding / project tasks to the OpenCode CLI
(`opencode run`) instead of a cloud model called from inside the app.

Why: direct Gemini coding calls hit Google 503s ("model experiencing high
demand") that killed entire builds. OpenCode reads its own provider config,
runs headless with `--auto`, does the real file work in a folder, and
streams JSON events back. We parse those events and return the final
assistant answer so JARVIS can speak it.

Modes (parameter `mode`):
  * "build"  → full project build (plans, writes files, installs deps,
                runs and iterates until it works).
  * "code"   → single code-file operation: write / edit / explain / run /
                optimize (set `code_action`).
  * "ask"    → plain question / answer through OpenCode, no file work.

After a write/edit/optimize/build finishes, the produced file (or the project
folder) is opened on the user's screen automatically — HTML files in the
browser, everything else with the OS default handler.

Drop-in: copy this file into the JARVIS "plugins/" folder and restart.
Self-contained: stdlib only; the OpenCode CLI is found via PATH shims
(npm global .cmd / .bat on Windows). Provider/auth is OpenCode's own.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import OrderedDict
from pathlib import Path


# ── Project / config resolution ──────────────────────────────────────────────

def _candidate_roots() -> list[Path]:
    """Possible project roots to look for config/api_keys.json in."""
    here = Path(__file__).resolve()
    roots = [
        here.parent,                       # plugins/ dir (installed)
        here.parent.parent,                # <project>/ (installed in plugins/)
        here.parent.parent.parent,         # Desktop (file placed on Desktop)
        Path.home() / "Desktop" / "JarvisProjects",
        Path.home() / "Desktop" / "slight works",
    ]
    seen, out = set(), []
    for p in roots:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _load_config() -> dict:
    for root in _candidate_roots():
        try:
            return json.loads((root / "config" / "api_keys.json").read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}


# ── Config helpers ───────────────────────────────────────────────────────────

# The model works and is free. Override via config: "opencode_model".
DEFAULT_MODEL = "opencode/big-pickle"

# A build that plans, writes, installs deps and iterates can take minutes.
BUILD_TIMEOUT = 900
CODE_TIMEOUT  = 420
ASK_TIMEOUT   = 180


def get_opencode_model() -> str:
    m = (_load_config().get("opencode_model") or "").strip()
    return _normalize_model(m) or _free_fallback_model()


# ── Per-plugin settings (rendered by the ⚙ plugin settings panel) ───────────

def _plugin_setting(key: str, default=None):
    """Read one value from the 'opencode_bridger' plugin_config namespace.

    Works when running inside JARVIS (config_manager persists through the
    settings UI) and degrades to `default` in standalone CLI use / on any error.
    """
    try:
        from memory.config_manager import get_plugin_setting
        v = get_plugin_setting("opencode_bridger", key, None)
        if v is not None:
            return v
    except Exception:
        pass
    return default


def _normalize_model(m: str) -> str:
    """Only OpenCode free models are allowed.

    Any model that is not in the currently available free list (paid, Ollama,
    a bare id, or a removed model) is replaced with an available free one, so
    the plugin keeps working even after OpenCode updates its model catalogue.
    """
    m = (m or "").strip()
    avail = _available_free_models()
    if m and m.startswith("opencode/") and (not avail or m in avail):
        return m
    if avail:
        for pref in _PREFERRED_MODELS:
            if pref in avail:
                return pref
        return avail[0]
    return "opencode/big-pickle"


def get_small_model() -> str:
    """Fast model for simple tasks — first available preferred free model."""
    m = (str(_plugin_setting("small_model") or "").strip())
    avail = _available_free_models()
    if m and m.startswith("opencode/") and (not avail or m in avail):
        return m
    for pref in _PREFERRED_MODELS:
        if (not avail) or pref in avail:
            return pref
    if avail:
        return avail[0]
    return "opencode/big-pickle"


def get_large_model() -> str:
    """Big model for full builds — first available preferred free model."""
    m = (str(_plugin_setting("large_model") or "").strip())
    avail = _available_free_models()
    if m and m.startswith("opencode/") and (not avail or m in avail):
        return m
    for pref in _PREFERRED_MODELS:
        if (not avail) or pref in avail:
            return pref
    if avail:
        return avail[0]
    return "opencode/big-pickle"


def get_auto_model() -> bool:
    """True = pick the model by task complexity (small for quick jobs, large
    for projects). False = always use the large model."""
    v = _plugin_setting("auto_model", True)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def get_projects_dir() -> Path:
    """Folder where JARVIS builds projects. Config overridable; everything
    JARVIS creates lives under Desktop\\slight works by default."""
    raw = (str(_plugin_setting("projects_dir") or "").strip()
           or (_load_config().get("opencode_projects_dir") or "").strip())
    if raw:
        p = Path(raw).expanduser()
        if p.is_absolute():
            return p
        return Path.home() / p
    return Path.home() / "Desktop" / "slight works"


# ── Task-aware model routing ─────────────────────────────────────────────────

_BIG_KEYWORDS = (
    "project", "app ", "app)", "api ", "backend", "database", "multi-file",
    "multiple files", "several files", " system", "rest api", "frontend",
    "full-stack", "full stack", "website", "game engine", "package",
    "build an app", "make an app", "create an app", "module", "microservice",
    "docker", "kubernetes", "authentication", "login system",
)


def _pick_model(mode: str, prompt: str, action: str = "",
                explicit: str = "") -> str:
    """Choose the OpenCode model for a task.

    Precedence: an explicit per-call 'model' param, then the settings-driven
    heuristic below, then (auto_model off) the large model for everything.
    Simple jobs — a single HTML page (like a 3D cube), a script, plain
    Q&A — get the fast cloud model; real projects get the big one.
    """
    if str(explicit or "").strip():
        return _normalize_model(str(explicit).strip())
    if not get_auto_model():
        return get_large_model()

    mode   = (mode or "code").lower().strip()
    action = (action or "").lower().strip()

    if mode == "ask":
        return get_small_model()
    if mode == "build":
        return get_large_model()
    if action in ("explain", "run"):
        return get_small_model()

    text = prompt or ""
    low  = " " + text.lower() + " "
    score = sum(2 for kw in _BIG_KEYWORDS if kw in low)
    if len(text) > 600:
        score += 1
    if score >= 2:
        return get_large_model()
    return get_small_model()


def get_opencode_enabled() -> bool:
    return bool(_load_config().get("use_opencode", True))


# ── OpenCode CLI helpers ─────────────────────────────────────────────────────

def _find_opencode() -> tuple[str, bool]:
    """Locate the opencode CLI.

    On Windows the npm shim installs as opencode.ps1 first; subprocess without
    a shell resolves PATHEXT, which prefers .CMD, so an explicit lookup is
    safer than relying on `opencode` resolving correctly.
    """
    for cand in (
        shutil.which("opencode"),
        shutil.which("opencode.cmd"),
        shutil.which("opencode.bat"),
        str(Path.home() / "AppData" / "Roaming" / "npm" / "opencode.cmd"),
        r"C:\Program Files\opencode\opencode.exe",
    ):
        if cand:
            return cand, True
    return "opencode", False


# Preferred free models (verified working). Used when available; otherwise we
# fall back to auto-classification of whatever OpenCode currently offers.
# Ordered by reliability — first working one wins.
_PREFERRED_MODELS = (
    "opencode/big-pickle",
    "opencode/nemotron-3.5-lightning-free",
    "opencode/flint-40b-free",
    "opencode/tidepool-alpha-free",
    "opencode/nemotron-3.5-super-vl-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/longcat-2.5-free",
    "opencode/hy4-flash-free",
    "opencode/iceman-free",
    "opencode/beam-free",
    "opencode/deepseek-v4.1-flash-free",
)

# ── Dynamic free-model discovery ─────────────────────────────────────────────
# OpenCode's free model list changes over time (models get added/removed).
# Instead of hardcoding names that may disappear, we query `opencode models`
# at runtime and classify the result into "fast" (simple tasks) and "complex"
# (builds). This keeps the plugin working even after OpenCode updates.

_MODEL_CACHE: dict = {"ts": 0.0, "models": []}
_MODEL_CACHE_TTL = 300.0  # seconds


def _available_free_models(force: bool = False) -> list[str]:
    """Current list of free OpenCode models (opencode/*). Cached 5 min."""
    import time as _t
    now = _t.time()
    if (not force and _MODEL_CACHE["models"]
            and (now - _MODEL_CACHE["ts"]) < _MODEL_CACHE_TTL):
        return list(_MODEL_CACHE["models"])
    cmd, found = _find_opencode()
    if not found:
        return list(_MODEL_CACHE["models"])
    try:
        kwargs = {"capture_output": True, "text": True, "timeout": 30,
                  "encoding": "utf-8", "errors": "replace"}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run([cmd, "models"], **kwargs)
        models = []
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if line.startswith("opencode/"):
                models.append(line)
        if models:
            _MODEL_CACHE["models"] = models
            _MODEL_CACHE["ts"] = now
    except Exception:
        pass
    return list(_MODEL_CACHE["models"])


def _free_fallback_model() -> str:
    avail = _available_free_models()
    for pref in _PREFERRED_MODELS:
        if (not avail) or pref in avail:
            return pref
    if avail:
        return avail[0]
    return "opencode/big-pickle"


def _stream_events(raw: str):
    """Parse opencode `--format json` output line by line.

    Yields dicts shaped like:
        {"type": "text", "messageID": ..., "text": "..."}      assistant text
        {"type": "tool",  "tool": "bash", "input": {...}}      tool invocation
        {"type": "file",  "path": "...", "action": "write"}    file write
        {"type": "error", "error": "..."}                      failure
    """
    for line in raw.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue

        etype = ev.get("type")
        part  = ev.get("part") or {}

        if etype == "text" and part.get("type") == "text":
            txt = (part.get("text") or "").strip()
            if txt:
                yield {
                    "type":      "text",
                    "messageID": part.get("messageID"),
                    "id":        part.get("id"),
                    "text":      txt,
                    "final":     bool(part.get("time", {}).get("end")),
                }
        elif etype == "tool" and part.get("type") == "tool":
            state = part.get("state") or {}
            yield {
                "type": "tool",
                "tool": part.get("tool"),
                "input": state.get("input"),
                "output": state.get("output"),
            }
        elif etype == "file":
            yield {
                "type":   "file",
                "path":   part.get("path"),
                "action": part.get("action"),
            }
        elif etype == "error":
            err = ev.get("error") or {}
            if isinstance(err, dict):
                data = err.get("data")
                msg = (
                    (data.get("message") if isinstance(data, dict) else None)
                    or err.get("message")
                    or err.get("type")
                    or str(err)
                )
            else:
                msg = str(err or "opencode error")
            yield {"type": "error", "error": str(msg)}


def _extract_answer(events) -> tuple[str, str | None]:
    """From parsed events return (final_assistant_text, error_or_None)."""
    messages: OrderedDict = OrderedDict()
    error = None

    for ev in events:
        t = ev.get("type")
        if t == "text":
            mid = ev.get("messageID") or "orphan"
            parts = messages.setdefault(mid, OrderedDict())
            pid = ev.get("id") or f"p{len(parts)}"
            parts[pid] = ev.get("text", "")
        elif t == "error":
            error = ev.get("error") or "opencode reported an error"

    if not messages:
        return "", error

    ordered = list(messages.items())
    last_text = "\n".join(list(ordered[-1][1].values()))
    if not last_text.strip() and len(ordered) > 1:
        for mid, parts in reversed(ordered):
            joined = "\n".join(list(parts.values()))
            if joined.strip():
                last_text = joined
                break
    return last_text.strip(), error


def _collect_written(events, cwd=None) -> list:
    """Resolved, deduped paths of files opencode wrote during this run that
    still exist on disk. Relative paths are anchored to the working dir."""
    seen: list = []
    known: set = set()
    base = Path(cwd) if cwd else None
    for ev in events:
        if ev.get("type") != "file":
            continue
        raw = ev.get("path") or ev.get("filePath") or ""
        if not raw:
            continue
        path = Path(raw)
        if not path.is_absolute() and base:
            path = base / path
        try:
            rp = path.resolve()
        except Exception:
            continue
        if rp not in known:
            known.add(rp)
            seen.append(rp)
    return [p for p in seen if p.exists()]


def _shell_open(path: Path) -> bool:
    """Open a file/folder with the OS default handler, cross-platform."""
    try:
        if os.name == "nt":
            os.startfile(str(path))
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(path)],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return True
        opener = shutil.which("xdg-open") or shutil.which("open")
        if opener:
            subprocess.Popen([opener, str(path)],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return True
    except Exception:
        return False
    return False


def _emit(player, method: str, *args) -> None:
    """Call player.<method>(*args) if it exists — plugins stay drop-in."""
    if player is None:
        return
    fn = getattr(player, method, None)
    if fn:
        try:
            fn(*args)
        except Exception:
            pass


def _open_result(files, folder=None, log=None, emit=None) -> str:
    """Open whatever the coding run produced. Prefers an .html file (default
    browser), then a single file, then the project folder. Never opens anything
    when no file was actually written (the run produced nothing). Returns a
    short sentence to append to the answer so JARVIS knows it already opened.
    `emit` (optional) is called with a sighting line for the live HUD feed."""
    def _say(msg):
        try:
            if log:
                log(msg)
        except Exception:
            pass

    def _see(msg):
        try:
            if emit:
                emit(msg)
        except Exception:
            pass

    if not files:
        return ""

    for p in files:
        if p.suffix.lower() in (".html", ".htm"):
            _say(f"[OpenCodeBridge] opening in browser: {p}")
            _see(f"JARVIS opened in browser: {p.name}")
            if _shell_open(p):
                return " I opened it in your browser."
    if len(files) == 1:
        _say(f"[OpenCodeBridge] opening: {files[0]}")
        _see(f"JARVIS opened: {files[0].name}")
        if _shell_open(files[0]):
            return " I opened it on your screen."
    folder = folder or files[0].parent

    if folder:
        folder = Path(folder)
        if folder.exists():
            _say(f"[OpenCodeBridge] opening folder: {folder}")
            _see(f"JARVIS opened folder: {folder.name}")
            if _shell_open(folder):
                return " I opened the folder on your screen."
    return ""


_EXT_HINTS = {
    "html": ".html", "htm": ".htm", "python": ".py", "py": ".py",
    "javascript": ".js", "js": ".js", "css": ".css", "json": ".json",
    "csv": ".csv", "txt": ".txt", "markdown": ".md", "md": ".md",
}


def _infer_target(desc: str) -> str:
    """Pick a sensible file name for a write when JARVIS gave none. An explicit
    filename in the request wins (quoted first, so spaces stay inside quotes);
    otherwise the language/type mentioned drives an extension (so the result is
    never a nameless 'blank' file)."""
    low = desc.lower()
    m = re.search(r'["\'`]([A-Za-z0-9_\- ]+\.[A-Za-z0-9]{1,5})["\'`]', desc)
    if m:
        return m.group(1).strip()
    m = re.search(r'\b([\w\-]+\.\w{1,5})\b', low)
    if m:
        return m.group(1)
    for word, ext in _EXT_HINTS.items():
        if word in low:
            return "result" + ext
    return "result.txt"


# A credit/limit failure from a paid OpenRouter model should never kill a task:
# retry once on a fully-free OpenCode model (same auth as the big model).
FREE_FALLBACK_MODEL = None  # resolved dynamically via _free_fallback_model()
_CREDIT_ERR = re.compile(
    r"credit|max_token|insufficient|quota|limit|upgrade|payment|billing",
    re.IGNORECASE)


def _is_credit_error(error: str) -> bool:
    return bool(error) and bool(_CREDIT_ERR.search(error))


def _run_cli(args, timeout):
    """One headless `opencode run` invocation. Returns (raw, events, started)."""
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text":   True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    started = time.time()
    try:
        proc = subprocess.run(args, **kwargs)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"OpenCode timed out after {timeout}s.\n{(e.stdout or '')[-800:]}")
    except FileNotFoundError:
        raise RuntimeError("OpenCode command could not be started.")
    raw = (proc.stdout or "")
    try:
        events = list(_stream_events(raw))
    except Exception:
        events = []
    return raw, events, started


def open_code(prompt: str, cwd=None, model: str | None = None,
              timeout: int = CODE_TIMEOUT, log=None,
              files_out=None) -> str:  # files_out: list, appended with written files
    """Run `prompt` through OpenCode headlessly and return the final answer."""
    if not get_opencode_enabled():
        raise RuntimeError("OpenCode bridge is disabled in config (use_opencode=false).")

    cmd, found = _find_opencode()
    if not found:
        raise RuntimeError("OpenCode CLI not found. Run: npm i -g opencode-ai")

    model = _normalize_model(model or get_opencode_model())
    base = [cmd, "run", "--format", "json", "--auto"]
    full_prompt = prompt
    if cwd:
        cwd = Path(cwd)
        cwd.mkdir(parents=True, exist_ok=True)
        base += ["--dir", str(cwd)]
        full_prompt += (
            "\n\nCONTEXT: This task was requested by Slighty, an AI assistant, "
            "on behalf of the user. You are running as a coding backend for "
            "Slighty. After completing the task, reply with a SHORT, "
            "spoken-friendly summary (under 5 lines) of what was done, the "
            "file list, and where the files are, so it can be relayed to the "
            "user by voice.\n\n"
            "SANDBOX: Work ONLY inside the current working directory "
            f"({cwd}). Use RELATIVE paths only — never absolute paths. "
            "NEVER read, write, or access any file or folder outside the "
            "current working directory. Do not touch the user's home "
            "directory, Desktop (except the working folder), Documents, or "
            "any other location. All output must go inside the working "
            "directory. Do NOT access the internet or install anything "
            "outside the working directory without being asked."
        )

    # The `.cmd`/`.bat` npm shims on Windows re-quote arguments through cmd.exe,
    # which splits a multi-line string into several args — so newlines must be
    # collapsed. A single-line prompt survives the shim intact.
    full_prompt = " ".join(full_prompt.split())

    started = time.time()

    # Build the candidate model list: the chosen one first, then every other
    # available free model, so a rate-limited / daily-capped / unavailable
    # model automatically falls through to the next one.
    avail = _available_free_models()
    candidates = [model]
    for m in (list(_PREFERRED_MODELS) + (avail or [])):
        if m and m not in candidates:
            candidates.append(m)
    # Cap to avoid endless retries.
    candidates = candidates[:6]

    def _go(mdl: str) -> tuple[str, str | None, list, str, float]:
        try:
            log(f"Starting OpenCode {mdl}...")
        except Exception:
            pass
        raw, events, st = _run_cli(base + ["--model", mdl, full_prompt],
                                   timeout)
        answer, error = _extract_answer(events)
        return answer, error, events, raw, st

    answer, error, events, raw, last_started = "", None, [], "", started
    used_fallback = False
    for idx, mdl in enumerate(candidates):
        try:
            a, e, ev, r, st = _go(mdl)
        except Exception as ex:
            a, e, ev, r, st = "", str(ex), [], "", time.time()
        if a.strip():
            answer, error, events, raw, last_started = a, e, ev, r, st
            if idx > 0:
                used_fallback = True
            break
        # Failed — try next model.
        if e:
            try:
                log(f"[OpenCodeBridge] {mdl} failed "
                    f"({str(e)[:80]}) — trying next model")
            except Exception:
                pass
        answer, error, events, raw, last_started = a, e, ev, r, st
    else:
        # All candidates exhausted.
        used_fallback = True

    if files_out is not None:
        try:
            for p in _collect_written(events, cwd):
                if p not in files_out:
                    files_out.append(p)
        except Exception:
            pass

    if log:
        try:
            for ev in events:
                if ev["type"] == "tool":
                    out = ev.get("input")
                    brief = ""
                    if isinstance(out, dict):
                        brief = str(out.get("command") or out.get("filePath") or "")
                    log(f"[OpenCodeBridge] 🔧 {ev.get('tool')} {brief}".rstrip())
                elif ev["type"] == "file":
                    log(f"[OpenCodeBridge] 📝 {ev.get('action')}: {ev.get('path')}")
        except Exception:
            pass

    if log:
        try:
            log(f"[OpenCodeBridge] {'retried on free model, ' if used_fallback else ''}"
                f"done in {int(time.time() - started)}s")
        except Exception:
            pass

    if not answer:
        if error:
            raise RuntimeError(f"OpenCode failed: {error}")
        tail = raw.strip()[-300:]
        raise RuntimeError(f"OpenCode produced no output.\n{tail}")

    return answer


def build_project(description: str, language: str = "python",
                  project_name: str = "", cwd=None,
                  timeout: int = BUILD_TIMEOUT,
                  model: str | None = None, log=None,
                  files_out=None) -> str:
    """One-shot full-project build routed through OpenCode."""
    lang = (language or "python").strip()
    base = Path(cwd) if cwd else get_projects_dir()
    name = (project_name or "").strip() or "jarvis_project"
    name = "".join(c for c in name if c.isalnum() or c in ("_-")) or "project"

    target = base if cwd else (base / name)
    target.mkdir(parents=True, exist_ok=True)

    prompt = (
        "CONTEXT: This task was requested by Slighty, an AI assistant, on "
        "behalf of the user. You are running as a coding backend for Slighty. "
        "After completing the task, reply with a SHORT, spoken-friendly "
        "summary (under 5 lines) of what was built, the file list, whether "
        "it runs, and where the files are, so it can be relayed to the user "
        "by voice.\n\n"
        "You are a coding agent performing a real build task. Do the work: "
        "create the project files, install dependencies if needed, "
        "run the project, read errors, fix them, and iterate until it works or "
        "you have made several attempts. Reply with a SHORT summary under 8 "
        "lines: what was built, the file list, whether it runs, and the "
        "absolute path.\n\n"
        "Rules: complete runnable code, no stubs or TODO placeholders; keep "
        "imports consistent across files; use RELATIVE paths inside the target "
        "directory only.\n\n"
        "SANDBOX: Work ONLY inside the target folder below. Use RELATIVE "
        "paths only. NEVER read, write, or access any file or folder outside "
        "the target folder. Do not touch the user's home directory, Desktop "
        "(except the target folder), Documents, or any other location.\n\n"
        "IMPORTANT: after verifying the project builds/runs, STOP any "
        "long-running dev server or background process you started (Ctrl-C or "
        "kill before finishing), otherwise the session hangs.\n\n"
        f"TARGET FOLDER (absolute; create all files inside it): {target}\n"
        f"Project folder name: {name}.\n"
        f"LANGUAGE/STACK: The project MUST be written in {lang} — use {lang} "
        f"for every source file. Do not switch to another language or "
        f"scaffold a different stack.\n\n"
        f"USER TASK: {description.strip()}"
    )
    return open_code(prompt, cwd=target, timeout=timeout, model=model, log=log,
                     files_out=files_out)


def code_request(params: dict, log=None, files_out=None,
                 model: str | None = None) -> str:
    """Single code-file request (write/edit/explain/run/optimize) via OpenCode."""
    action = (params.get("code_action") or params.get("action") or "write").strip().lower()
    desc   = (params.get("query") or params.get("description") or "").strip()
    out_path = (params.get("output_path") or "").strip()
    file_path = (params.get("file_path") or "").strip()
    code   = (params.get("code") or "").strip()

    if action == "explain":
        if not file_path:
            raise RuntimeError("Please provide a file path to explain.")
        prompt = (
            "CONTEXT: This task was requested by Slighty, an AI assistant, on "
            "behalf of the user. Reply with a clear, spoken-friendly explanation.\n\n"
            "Explain this code in simple, clear language — what it does, how it "
            "works, and any important details. Be concise:\n\n"
            f"TASK: {desc}\nFILE: {file_path}\nCODE:\n{code or '(see attached file)'}"
        )
        return open_code(prompt, cwd=None, model=model, log=log, files_out=files_out)

    if action == "run":
        if not file_path:
            raise RuntimeError("Please provide a file path to run.")
        prompt = (f"Run the file {file_path} and report the result. "
                  "If it fails, diagnose the error and tell me how to fix it.")
        return open_code(prompt, model=model, log=log, files_out=files_out)

    if action == "edit":
        if not file_path:
            raise RuntimeError("Please provide a file path to edit.")
        prompt = (f"Edit the file {file_path}.\n"
                  f"CHANGE: {desc or '(see natural-language instruction below)'}\n\n"
                  "Apply the change, keep everything else intact, save the file, "
                  "and reply with a short summary of what changed.")
        return open_code(prompt, model=model, log=log, files_out=files_out)

    if action == "optimize":
        target = (f"Optimize the file {file_path}." if file_path
                  else "Optimize the code below.")
        prompt = (f"{target}\n"
                  "Goal: cleaner, faster, idiomatic code — remove dead code, "
                  "improve readability and performance, keep the same behavior. "
                  "Save the improved version in place (or to a new file if no "
                  "file is given), then summarize the changes.\n"
                  f"CODE:\n{code or '(see file)'}")
        return open_code(prompt, model=model, log=log, files_out=files_out)

    if action == "build":
        return build_project(desc, params.get("language") or "python",
                             params.get("project_name") or "", None,
                             model=model, log=log, files_out=files_out)

    # write
    target = out_path or file_path or _infer_target(desc)
    prompt = (
        "You must actually create this file and save it to disk — do NOT refuse "
        "and do NOT ask for clarification. Use the task below; no stubs or "
        "placeholders.\n\n"
        f"File: {target}\n"
        f"Task: {desc}\n\n"
        "When done, reply with a short confirmation: the absolute path of the "
        "saved file and a one-line summary of what it does."
    )
    write_cwd = get_projects_dir()
    return open_code(prompt, cwd=write_cwd, model=model, log=log, files_out=files_out)


def quick_ask(prompt: str, timeout: int = ASK_TIMEOUT, log=None,
              model: str | None = None) -> str:
    """Plain question/answer through OpenCode, no file work implied."""
    return open_code(prompt.strip(), cwd=None, timeout=timeout, model=model, log=log)


# ── Plugin entry point ───────────────────────────────────────────────────────

def run(parameters: dict, player=None, session_memory=None) -> str:
    """mode: build | code | ask. Never raises — returns a spoken string."""
    params = parameters or {}
    mode = (params.get("mode") or "code").lower().strip()
    if player:
        try:
            player.write_log(f"[OpenCodeBridge] 🧠 mode={mode}")
        except Exception:
            pass

    try:
        log = lambda m: player.write_log(m) if player else None  # noqa: E731
        files: list = []
        sight = lambda m: _emit(player, "push_sighting", m)       # noqa: E731

        # ── task-aware model selection ────────────────────────────────────
        prompt_text = (params.get("query") or params.get("description")
                       or params.get("code") or "")
        action = (params.get("code_action") or params.get("action") or "").strip()
        model = _pick_model(mode, str(prompt_text), action,
                            explicit=str(params.get("model") or ""))
        try:
            log(f"[OpenCodeBridge] ⚙ model={model}")
        except Exception:
            pass

        if mode == "build":
            desc = params.get("query") or params.get("description") or "a project"
            if player:
                try:
                    player.write_log(f"[OpenCodeBridge] 🔨 building: {desc[:60]}")
                except Exception:
                    pass
            answer = build_project(
                description=desc,
                language=params.get("language") or "python",
                project_name=params.get("project_name") or "",
                timeout=int(params.get("timeout") or BUILD_TIMEOUT),
                model=model,
                log=log,
                files_out=files,
            )
            for f in files:
                sight(f"JARVIS created: {f.name}")
            pname = "".join(c for c in (params.get("project_name") or "jarvis_project")
                            if c.isalnum() or c in ("_-")) or "project"
            return answer + _open_result(files, folder=get_projects_dir() / pname,
                                         log=log, emit=sight)

        if mode == "ask":
            prompt = params.get("query") or params.get("description") or ""
            if not prompt.strip():
                return "Please provide a question for OpenCode to answer."
            return quick_ask(
                prompt,
                timeout=int(params.get("timeout") or ASK_TIMEOUT),
                model=model,
                log=log,
            )

        action = (params.get("code_action") or params.get("action") or "write").strip().lower()
        answer = code_request(params, log=log, files_out=files, model=model)
        if action in ("write", "edit", "optimize"):
            for f in files:
                sight(f"JARVIS created: {f.name}")
            return answer + _open_result(files, folder=get_projects_dir(),
                                         log=log, emit=sight)
        return answer

    except Exception as e:
        if player:
            try:
                player.write_log(f"[OpenCodeBridge] ❌ {e}")
            except Exception:
                pass
        return f"Sir, the OpenCode operation failed: {e}"


PLUGIN = {
    "name": "opencode_bridger",
    "description": (
        "OPENCODE BRIDGER — routes coding/project work through the OpenCode CLI "
        "on this machine instead of a cloud model. mode='build' builds a full "
        "project from a description (plans, writes files, installs deps, runs "
        "and iterates). mode='code' does one file operation (write/edit/"
        "explain/run/optimize via 'code_action'). mode='ask' answers a plain "
        "question locally. The model is auto-picked by task size: simple tasks "
        "(a single page like a 3D cube, one script, plain questions) use the "
        "fast cloud model; big multi-file projects use the large model. Use "
        "for: 'build me an app that does X', 'create a python script that...', "
        "'edit this file', 'write this code', 'explain this file', long "
        "multi-file coding tasks. The finished result is auto-opened on the "
        "user's screen (HTML → browser, others → default handler, multi-file "
        "builds → the project folder under Desktop\\jarvis works). Do NOT use "
        "for web research — that's multi_parallel_web_search."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "mode": {
                "type": "STRING",
                "enum": ["build", "code", "ask"],
                "description": (
                    "'build' = full project build, 'code' = one file operation, "
                    "'ask' = plain question."
                ),
            },
            "query": {
                "type": "STRING",
                "description": (
                    "For build: the project description. For code: the change "
                    "instruction. For ask: the question."
                ),
            },
            "code_action": {
                "type": "STRING",
                "enum": ["write", "edit", "explain", "run", "optimize"],
                "description": "For mode='code': the operation to run on the file.",
            },
            "language": {
                "type": "STRING",
                "description": "For build: the programming language / stack (default python).",
            },
            "project_name": {
                "type": "STRING",
                "description": "For build: the project folder name (optional).",
            },
            "file_path": {
                "type": "STRING",
                "description": "For code: the file to write/edit/explain/run/optimize.",
            },
            "code": {
                "type": "STRING",
                "description": "For code: code content when no file is given.",
            },
            "output_path": {
                "type": "STRING",
                "description": "For code: where to save a newly written file.",
            },
            "model": {
                "type": "STRING",
                "description": (
                    "Optional explicit OpenCode model id override, e.g. "
                    "'opencode/big-pickle' or 'opencode/nemotron-3.5-lightning-free'. "
                    "When omitted, JARVIS auto-picks by task complexity."
                ),
            },
        },
        "required": ["mode"],
    },
}


# ── Settings panel schema (rendered by the ⚙ plugin settings button) ─────────

PLUGIN_SETTINGS = {
    "namespace": "opencode_bridger",
    "title": "OpenCode bridge — models & projects path",
    "fields": [
        {
            "key": "small_model",
            "type": "text",
            "label": "Fast model (simple tasks)",
            "placeholder": "opencode/nemotron-3.5-lightning-free",
            "default": "opencode/nemotron-3.5-lightning-free",
        },
        {
            "key": "large_model",
            "type": "text",
            "label": "Big model (projects)",
            "placeholder": "opencode/big-pickle",
            "default": "opencode/big-pickle",
        },
        {
            "key": "auto_model",
            "type": "toggle",
            "label": "Auto-pick model by task (OFF = always big model)",
            "default": True,
        },
        {
            "key": "projects_dir",
            "type": "text",
            "label": "Projects folder",
            "placeholder": "Desktop\\slight works",
            "default": "Desktop\\slight works",
        },
    ],
}


if __name__ == "__main__":
    # CLI smoke test:
    #   python opencode_bridger.py ask "Say exactly: bridge-ok"
    _mode = sys.argv[1] if len(sys.argv) > 1 else "ask"
    _text = " ".join(sys.argv[2:]) or ("Reply with exactly: bridge-ok"
                                       if _mode == "ask" else "a project")
    print(run({"mode": _mode, "query": _text}))