"""Slighty V0.1.9 — Application launcher."""
from __future__ import annotations

import asyncio
import os
import platform
import subprocess
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

if platform.system() == "Windows":
    _OrigPopen = subprocess.Popen

    class _SilentPopen(_OrigPopen):
        def __init__(self, args, **kw):
            kw["creationflags"] = kw.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
            kw.pop("startupinfo", None)
            super().__init__(args, **kw)

    subprocess.Popen = _SilentPopen

for _stream in ("stdout", "stderr"):
    try:
        _s = getattr(sys, _stream, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

try:
    from core import tls as _tls
    _tls.install()
except Exception:
    pass

try:
    import faulthandler as _fh
    _log_path = Path(__file__).with_name("crash_log.txt")
    try:
        _fh_log = open(_log_path, "w", buffering=1, encoding="utf-8", errors="replace")
    except OSError:
        _fb_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Slighty"
        _fb_dir.mkdir(parents=True, exist_ok=True)
        _fh_log = open(_fb_dir / "crash_log.txt", "w", buffering=1, encoding="utf-8", errors="replace")
    _fh.enable(file=_fh_log)
    _orig_excepthook = sys.excepthook

    def _crash_hook(t, v, tb):
        try:
            _fh_log.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] {t.__name__}: {v}\n")
            traceback.print_exception(t, v, tb, file=_fh_log)
        except Exception:
            pass
        if platform.system() == "Windows" and Path(sys.executable).name.lower() == "pythonw.exe":
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0,
                    f"Slighty encountered a startup error:\n{t.__name__}: {v}\n\nDetails saved to: {_log_path}",
                    "Slighty Startup Error",
                    0x10,
                )
            except Exception:
                pass
        _orig_excepthook(t, v, tb)

    sys.excepthook = _crash_hook
    threading.excepthook = lambda a: _crash_hook(a.exc_type, a.exc_value, a.exc_traceback)
except Exception:
    pass

from core.orchestrator import LIVE_MODEL, SlightyOrchestrator, exit_process  # noqa: E402
from ui import SlightyUI  # noqa: E402


def main() -> None:
    if os.name == "nt":
        import ctypes
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\SLIGHTY_V019_overlay")
        if ctypes.windll.kernel32.GetLastError() == 183:
            print("[Slighty] Already running.")
            return

    ui = SlightyUI()
    holder: dict = {}

    def _runner() -> None:
        ui.wait_for_api_key()
        orch = SlightyOrchestrator(ui)
        holder["orch"] = orch
        try:
            asyncio.run(orch.run())
        except KeyboardInterrupt:
            pass
        except BaseException as exc:
            print(f"[Slighty] Runner crashed: {type(exc).__name__}: {exc!r}")
            traceback.print_exc()

    threading.Thread(target=_runner, daemon=True, name="slighty-orchestrator").start()
    ui.root.mainloop()

    orch = holder.get("orch")
    if orch is not None:
        try:
            orch.finish()
        except Exception:
            pass
    try:
        from core.win_mouse_hook import uninstall_global_click_guard
        uninstall_global_click_guard()
    except Exception:
        pass
    exit_process(0)


if __name__ == "__main__":
    main()
