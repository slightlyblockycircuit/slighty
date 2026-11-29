"""core/ollama_runtime.py - have Ollama running before a local model is asked anything.

JARVIS can be told to think with a model on this machine. That model does not
live in this process: it lives in Ollama, whose server is a separate background
program. Opening JARVIS does not start it, and nothing on screen says so. The
window says "online", the user speaks, and the turn dies on a connection
refused that would have fixed itself if the server had been up.

So at connect time, when the chosen language model is Ollama's, the server is
started - the tray app on Windows, `ollama serve` everywhere else - and the
connect waits, just long enough, for the port to answer. If it is already up
(the normal case, because it is a background program) this costs one localhost
request and nothing else happens.

On Windows the tray app is preferred over `ollama serve`, because that is what
puts the llama icon in the corner: the person can see it is running, click it
for the chat window, and stop it from there. Its main window is closed straight
away so it behaves like the autostart entry the installer adds - an icon, not
an open application. `ollama serve` stays as the fallback for an install whose
tray app is missing.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:11434"
_LOOPBACK = {"127.0.0.1", "localhost", "0.0.0.0", "::1"}


def base_url(cfg: dict | None) -> str:
    """The address this service listens on, with a sensible fallback."""
    url = str((cfg or {}).get("base_url") or "").strip().rstrip("/")
    return url or DEFAULT_URL


def is_ollama(cfg: dict | None) -> bool:
    """True when a provider config points at Ollama.

    The catalog entry is the reliable signal, because the panel stores which
    preset was picked. The port is the fallback for a config written before
    that entry existed: 11434 is Ollama's, and no other local server uses it.
    """
    cfg = cfg or {}
    if str(cfg.get("catalog") or "").strip().lower() == "ollama":
        return True
    url = base_url(cfg)
    authority = url.split("//", 1)[-1].split("/", 1)[0]
    port = authority.rsplit(":", 1)[-1] if ":" in authority else ""
    return port == "11434"


def _api_root(url: str) -> str:
    """The server root, not the OpenAI-compatible prefix.

    The stored address is "http://127.0.0.1:11434/v1" because that is what an
    OpenAI client needs; Ollama's own endpoints (/api/version) live one level
    up. Probing "/v1/api/version" answers 404 and would look like "not
    running" while the server was answering requests.
    """
    u = url.rstrip("/")
    if u.endswith("/v1"):
        u = u[:-3].rstrip("/")
    return u


def is_up(url: str | None = None, timeout: float = 1.5) -> bool:
    """Is the server answering? `/api/version` is the cheapest question it has."""
    target = _api_root(url or DEFAULT_URL) + "/api/version"
    try:
        with urllib.request.urlopen(target, timeout=timeout) as r:
            return int(getattr(r, "status", 200)) == 200
    except Exception:
        return False


def _hostname(url: str) -> str:
    authority = url.split("//", 1)[-1].split("/", 1)[0]
    if authority.startswith("["):
        return authority[1:].split("]", 1)[0]
    return authority.rsplit(":", 1)[0] if ":" in authority else authority


def _tray_app_path() -> str | None:
    """Where the Windows tray app lives, if it is installed."""
    if sys.platform != "win32":
        return None
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    for folder in (local / "Programs" / "Ollama", local / "Ollama"):
        app = folder / "ollama app.exe"
        if app.is_file():
            return str(app)
    return None


def _serve_exe_path() -> str | None:
    """The `ollama` binary that can run `serve`, if present."""
    if sys.platform == "win32":
        home = Path.home()
        local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        for folder in (local / "Programs" / "Ollama", local / "Ollama"):
            exe = folder / "ollama.exe"
            if exe.is_file():
                return str(exe)
    return shutil.which("ollama")


def _server_log():
    """Where the started server writes, so a failed load can be read later."""
    try:
        base = Path(os.environ.get("LOCALAPPDATA") or
                    (Path.home() / "AppData" / "Local")) / "Ollama"
        base.mkdir(parents=True, exist_ok=True)
        return open(base / "server.log", "a", encoding="utf-8", errors="replace")
    except Exception:
        return None


def _spawn(cmd: list[str], env: dict | None = None, out=None) -> bool:
    """Start a program that must outlive us and never flash a console."""
    sink = out if out is not None else subprocess.DEVNULL
    try:
        if sys.platform == "win32":
            flags = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                     | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                             stdout=sink, stderr=sink,
                             creationflags=flags, close_fds=True, env=env)
        else:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                             stdout=sink, stderr=sink,
                             start_new_session=True, close_fds=True, env=env)
        return True
    except FileNotFoundError:
        return False
    except OSError as e:
        print(f"[Ollama] could not start {cmd[0]}: {e}")
        return False


def _close_window(pid: int, timeout: float = 10.0) -> None:
    """Close the main window of a process, leaving the process (and its tray
    icon) running. Best effort, Windows only."""
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    deadline = time.monotonic() + timeout
    hwnd = 0
    while time.monotonic() < deadline and not hwnd:
        # Enumerate top-level windows belonging to this pid.
        found = {"h": 0}

        def cb(h, _):
            p = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid and user32.IsWindowVisible(h):
                found["h"] = h
                return False
            return True

        CMPFUNC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        user32.EnumWindows(CMPFUNC(cb), 0)
        hwnd = found["h"]
        if not hwnd:
            time.sleep(0.25)
    if hwnd:
        # WM_CLOSE = 0x0010
        user32.PostMessageW(hwnd, 0x0010, 0, 0)


def _serve_env(url: str) -> dict | None:
    """A non-default port has to be told to the server we start."""
    authority = url.split("//", 1)[-1].split("/", 1)[0]
    if not authority or authority in ("127.0.0.1:11434", "localhost:11434",
                                       "0.0.0.0:11434"):
        return None
    env = dict(os.environ)
    env["OLLAMA_HOST"] = authority
    return env


def _app_already_running() -> bool:
    """Is the tray app already running?"""
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq ollama app.exe", "/FO", "CSV", "/NH"],
            text=True, stderr=subprocess.DEVNULL, timeout=5,
        )
        return "ollama app.exe" in out.lower()
    except Exception:
        return False


def ensure_running(cfg: dict | None = None, log=None, timeout: float = 60.0) -> bool:
    """Make the server reachable. True if it is, or became so within `timeout`.

    `log` is any callable taking one line, normally `ui.write_log`, so the
    start-up says what it is doing instead of appearing to hang for half a
    minute if the server is cold or absent.
    """
    url = base_url(cfg)
    # If the server is already up AND the tray app is the one hosting it,
    # nothing to do.
    if is_up(url) and (sys.platform != "win32" or _app_already_running()):
        return True

    say = log or (lambda _text: None)

    if _hostname(url) not in _LOOPBACK:
        say(f"SYS: Ollama at {_hostname(url)} is not answering. It runs on "
            f"another machine, so it has to be started there.")
        return False

    # If the server is up but only via a headless `serve` (no tray icon),
    # migrate to the tray app so the person can see and control Ollama.
    if is_up(url) and sys.platform == "win32":
        say("SYS: Ollama is running without a tray icon - restarting it in the tray...")
        try:
            subprocess.run(["taskkill", "/F", "/IM", "ollama.exe"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=5)
        except Exception:
            pass
        time.sleep(1.0)

    deadline = time.monotonic() + max(8.0, timeout)
    sink = _server_log()

    # Tell the user what's happening if we're actually starting (not migrating).
    if not is_up(url):
        say("SYS: Ollama is not running - starting it in the background...")

    # Prefer the tray app on Windows: it owns the server AND gives the icon.
    if sys.platform == "win32":
        app = _tray_app_path()
        if app:
            # Free the port if a headless server is holding it, so the app can bind.
            if not _app_already_running():
                try:
                    subprocess.run(["taskkill", "/F", "/IM", "ollama.exe"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=5)
                except Exception:
                    pass
                time.sleep(0.5)
            if not _app_already_running():
                try:
                    p = subprocess.Popen([app], stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
                    _close_window(p.pid)
                except Exception as e:
                    print(f"[Ollama] could not start tray app: {e}")
            # Wait for the server the app brings up.
            give_up = min(deadline, time.monotonic() + 40.0)
            while time.monotonic() < give_up:
                if is_up(url):
                    say("SYS: Ollama is ready.")
                    if sink is not None:
                        try:
                            sink.close()
                        except Exception:
                            pass
                    return True
                time.sleep(0.75)

    # Fallback: headless server.
    env = _serve_env(url)
    for cmd in ([[_serve_exe_path() or "ollama", "serve"]] if (_serve_exe_path() or shutil.which("ollama")) else []):
        if time.monotonic() >= deadline:
            break
        if not _spawn(cmd, env, sink):
            continue
        give_up = min(deadline, time.monotonic() + 22.0)
        while time.monotonic() < give_up:
            if is_up(url):
                say("SYS: Ollama is ready.")
                if sink is not None:
                    try:
                        sink.close()
                    except Exception:
                        pass
                return True
            time.sleep(0.75)

    if sink is not None:
        try:
            sink.close()
        except Exception:
            pass
    say("SYS: Ollama would not start. Install it from https://ollama.com, "
        "or choose another engine under ENGINE & PROVIDERS.")
    return False
