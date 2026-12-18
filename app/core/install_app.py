"""Slighty V0.1.9 — Windows dedicated app installer, shortcut creator, and non-destructive memory importer."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

from core.updater import CURRENT_VERSION

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent

# Folders/files excluded when installing into Program Files\Slighty (never exclude code in memory/ or config/).
_EXCLUDE_TOP = {".git", "__pycache__", ".venv", "venv", "env", "logs", "downloads", "screenshots", "reports", "launcher"}
_EXCLUDE_FILES = {"crash_log.txt", "START.bat", "LAUNCH.bat", "SLIGHTY_launch.bat", ".slighty_deps.sha256"}
_USER_DATA_EXACT = {
    "config/api_keys.json",
    "config/config.json",
    "config/voice_profile.npz",
    "config/voice_profile.json",
    "memory/long_term.json",
    "memory/routines.json",
}
_USER_DATA_PREFIXES = ("config/certs/", "config/whatsapp_web/", "memory/tasks/")
_DEPS_STAMP = ".slighty_deps.sha256"


def _compute_deps_signature(src: Path) -> str:
    req = src / "requirements.txt"
    payload = req.read_bytes() if req.is_file() else b""
    h = hashlib.sha256(payload)
    h.update(f"|py={sys.version_info.major}.{sys.version_info.minor}".encode("utf-8"))
    return h.hexdigest()


def deps_up_to_date(src_dir: Path | None = None, target_dir: Path | None = None) -> bool:
    """Return True if dependencies for `src_dir` were already installed cleanly."""
    src = Path(src_dir or BASE_DIR).resolve()
    dst = Path(target_dir or get_standard_install_dir()).resolve()
    stamp = dst / _DEPS_STAMP
    if not stamp.is_file():
        return False
    try:
        recorded = stamp.read_text(encoding="utf-8").strip()
    except Exception:
        return False
    if recorded != _compute_deps_signature(src):
        return False
    for mod in ("PyQt6", "sounddevice", "numpy"):
        try:
            __import__(mod)
        except Exception:
            return False
    return True


def mark_deps_installed(src_dir: Path | None = None, target_dir: Path | None = None) -> None:
    """Record current requirements signature after dependency setup succeeds."""
    src = Path(src_dir or BASE_DIR).resolve()
    dst = Path(target_dir or get_standard_install_dir()).resolve()
    dst.mkdir(parents=True, exist_ok=True)
    (dst / _DEPS_STAMP).write_text(_compute_deps_signature(src), encoding="utf-8")


def get_legacy_local_install_dir() -> Path:
    """Return the older per-user Programs path for migration/discovery."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else (Path.home() / "AppData" / "Local")
        return base / "Programs" / "Slighty"
    return Path.home() / ".local" / "share" / "Slighty"


def get_standard_install_dir() -> Path:
    """Return the standard Windows Program Files folder (C:\\Program Files\\Slighty)."""
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles") or os.environ.get("PROGRAMFILES") or r"C:\Program Files"
        return Path(pf) / "Slighty"
    if sys.platform == "darwin":
        return Path.home() / "Applications" / "Slighty"
    return Path.home() / ".local" / "share" / "Slighty"


def _pythonw_exe() -> str:
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.exists() else exe)


def _icon_path(app_dir: Path) -> str:
    for rel in ("assets/jarvis.ico", "config/jarvis.ico"):
        p = app_dir / rel
        if p.is_file():
            return str(p)
    return ""


def _start_menu_dir() -> Path:
    return (
        Path(os.environ.get("APPDATA", str(Path.home())))
        / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Slighty"
    )


def _write_uninstall_cmd(app_dir: Path) -> Path:
    """Write an uninstaller wrapper inside `app_dir` for Start Menu & Windows Apps."""
    cmd_path = app_dir / "Uninstall_Slighty.cmd"
    py = sys.executable
    pyw = _pythonw_exe()
    script = (
        "@echo off\n"
        "setlocal\n"
        f'"{pyw}" "{app_dir / "core" / "install_app.py"}" --uninstall-gui --target "{app_dir}"\n'
        "if errorlevel 1 (\n"
        f'    "{py}" "{app_dir / "core" / "install_app.py"}" --uninstall --target "{app_dir}"\n'
        ")\n"
    )
    try:
        cmd_path.write_text(script, encoding="utf-8")
    except OSError:
        pass
    return cmd_path


def create_desktop_shortcut(app_dir: Path | None = None) -> tuple[bool, str]:
    """Create/refresh Desktop and Start Menu shortcuts (including Uninstall) for `app_dir`."""
    if os.name != "nt":
        return False, "Windows shortcut creation only runs on Windows."
    root = Path(app_dir or BASE_DIR).resolve()
    launcher = root / "main.py"
    if not launcher.is_file():
        return False, f"main.py not found in {root}"

    targets: list[tuple[Path, str, str, str]] = []
    exe_path = root / "Slighty.exe"
    if exe_path.is_file():
        launch_target, launch_args = str(exe_path), ""
    else:
        launch_target, launch_args = _pythonw_exe(), f'"{launcher}"'
    ico = _icon_path(root)
    desktop_dir = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    if desktop_dir.is_dir():
        targets.append((desktop_dir / "Slighty.lnk", launch_target, launch_args, "Slighty AI Orchestrator"))
    start_dir = _start_menu_dir()
    try:
        start_dir.mkdir(parents=True, exist_ok=True)
        targets.append((start_dir / "Slighty.lnk", launch_target, launch_args, "Slighty AI Orchestrator"))
        uninst_cmd = root / "Uninstall_Slighty.cmd"
        if uninst_cmd.is_file():
            targets.append((start_dir / "Uninstall Slighty.lnk", "cmd.exe", f'/c ""{uninst_cmd}""', "Uninstall Slighty"))
    except OSError:
        pass
    if not targets:
        return False, "No writable Desktop or Start Menu shortcut folder found."

    lines = [
        "$ErrorActionPreference = 'Stop'",
        "$shell = New-Object -ComObject WScript.Shell",
    ]
    for lnk_path, tgt, args, desc in targets:
        lnk_s = str(lnk_path).replace("'", "''")
        tgt_s = str(tgt).replace("'", "''")
        args_s = str(args).replace("'", "''")
        root_s = str(root).replace("'", "''")
        desc_s = str(desc).replace("'", "''")
        lines.extend([
            f"$s = $shell.CreateShortcut('{lnk_s}')",
            f"$s.TargetPath = '{tgt_s}'",
            f"$s.Arguments = '{args_s}'",
            f"$s.WorkingDirectory = '{root_s}'",
            "$s.WindowStyle = 1",
            f"$s.Description = '{desc_s}'",
        ])
        if ico:
            ico_s = str(ico).replace("'", "''")
            lines.append(f"$s.IconLocation = '{ico_s}'")
        lines.append("$s.Save()")
    script = "\n".join(lines) + "\n"
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as fh:
            fh.write(script)
            tmp = fh.name
        kw = {"capture_output": True, "text": True, "timeout": 30}
        if sys.platform == "win32":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        res = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", tmp], **kw)
        Path(tmp).unlink(missing_ok=True)
        if res.returncode != 0:
            return False, (res.stderr or res.stdout or "PowerShell error").strip()[:180]
        return True, f"Desktop & Start Menu shortcuts created for {root}."
    except Exception as exc:
        return False, f"Shortcut failed: {exc}"


def _grant_user_write_acl(app_dir: Path, owner: str = "") -> None:
    """Grant the installing user Modify rights inside Program Files so Slighty saves memories & updates cleanly."""
    if os.name != "nt":
        return
    user = (owner or os.environ.get("USERNAME") or "").strip()
    if not user:
        return
    try:
        kw = {"capture_output": True, "text": True, "timeout": 30}
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        subprocess.run(
            ["icacls", str(app_dir), "/grant", f"{user}:(OI)(CI)M", "/T", "/Q"],
            **kw,
        )
    except Exception:
        pass


def _register_windows_app(app_dir: Path) -> None:
    """Register Slighty in Windows Installed Apps (HKLM for Program Files, with HKCU fallback)."""
    if sys.platform != "win32":
        return
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Slighty"
        uninst_cmd = _write_uninstall_cmd(app_dir)
        uninst_str = f'cmd.exe /c ""{uninst_cmd}""'
        ico = _icon_path(app_dir)

        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.CreateKey(hive, key_path) as k:
                    winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, "Slighty")
                    winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, CURRENT_VERSION)
                    winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, "slightlyblockycircuit")
                    winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, str(app_dir))
                    winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ, uninst_str)
                    if ico:
                        winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, ico)
                    winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
                    winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
                if hive == winreg.HKEY_LOCAL_MACHINE:
                    break
            except PermissionError:
                continue
    except Exception:
        pass


def remove_shortcuts() -> None:
    """Remove Desktop and Start Menu shortcuts for Slighty."""
    if os.name != "nt":
        return
    try:
        desktop_lnk = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop" / "Slighty.lnk"
        if desktop_lnk.exists():
            desktop_lnk.unlink()
    except OSError:
        pass
    try:
        start_dir = _start_menu_dir()
        if start_dir.is_dir():
            shutil.rmtree(start_dir, ignore_errors=True)
    except OSError:
        pass


def unregister_windows_app() -> None:
    """Remove Slighty Uninstall registration from HKLM and HKCU."""
    if sys.platform != "win32":
        return
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Slighty"
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                winreg.DeleteKey(hive, key_path)
            except OSError:
                pass
    except Exception:
        pass


def backup_user_data(app_dir: Path, backup_dir: Path | None = None) -> Path | None:
    """Copy personal memories, config, Voice Lock profile, reports & voices before uninstalling."""
    src = Path(app_dir).resolve()
    dst = Path(backup_dir) if backup_dir else (Path.home() / "Documents" / "Slighty Backup")
    copied = False
    for rel in ("config", "memory", "reports", "providers/voices"):
        s = src / rel
        if s.is_dir() and any(s.iterdir()):
            shutil.copytree(s, dst / rel, dirs_exist_ok=True)
            copied = True
    return dst if copied else None


def _dir_needs_elevation(target_dir: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        probe = target_dir / ".slighty_write_test"
        target_dir.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return False
    except OSError:
        return True


def schedule_uninstall_cleanup(app_dir: Path, *, delete_dir: bool = True) -> Path | None:
    """Spawn a detached cleanup script in %TEMP% to remove `app_dir` once Python/Slighty exits."""
    target = Path(app_dir).resolve()
    if not delete_dir or not target.exists():
        return None
    if os.name != "nt":
        shutil.rmtree(target, ignore_errors=True)
        return None

    need_admin = _dir_needs_elevation(target)
    bat = Path(tempfile.gettempdir()) / f"slighty_uninstall_{os.getpid()}.cmd"
    # Wait briefly for slighty / python process exit, then wipe Program Files\Slighty cleanly
    lines = [
        "@echo off",
        "ping 127.0.0.1 -n 3 >nul",
        f'if exist "{target}" rmdir /s /q "{target}"',
        'del /f /q "%~f0" >nul 2>&1',
    ]
    bat.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    try:
        if need_admin:
            bat_ps = str(bat).replace("'", "''")
            subprocess.Popen(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    f"Start-Process -FilePath '{bat_ps}' -Verb RunAs -WindowStyle Hidden",
                ],
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            subprocess.Popen(
                ["cmd.exe", "/c", str(bat)],
                creationflags=subprocess.CREATE_NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0),
            )
    except Exception:
        pass
    return bat


def uninstall_application(
    app_dir: Path | None = None,
    *,
    keep_user_data: bool = True,
    backup_dir: Path | None = None,
    delete_files: bool = True,
) -> tuple[bool, str]:
    """Uninstall Slighty: back up optional user data, remove shortcuts/registry, and remove install dir."""
    target = Path(app_dir or get_standard_install_dir()).resolve()
    if not target.exists() and (BASE_DIR / "main.py").is_file():
        target = BASE_DIR.resolve()

    saved_to: Path | None = None
    if keep_user_data and target.is_dir():
        saved_to = backup_user_data(target, backup_dir=backup_dir)

    remove_shortcuts()
    unregister_windows_app()
    if delete_files:
        schedule_uninstall_cleanup(target, delete_dir=True)

    note = f" Personal data backed up to {saved_to}." if saved_to else ""
    return True, f"Slighty has been uninstalled from {target}.{note}"


def _copy_app_tree(src: Path, dst: Path) -> int:
    """Copy application source & static assets to `dst`, never touching user data at `dst`."""
    dst.mkdir(parents=True, exist_ok=True)
    copied = 0
    for item in src.iterdir():
        name = item.name
        if name in _EXCLUDE_FILES or name.endswith(".log"):
            continue
        if item.is_dir():
            if name in _EXCLUDE_TOP:
                continue
            target_sub = dst / name
            for sub in item.rglob("*"):
                if "__pycache__" in sub.parts or sub.suffix in (".pyc", ".pyo", ".onnx", ".db", ".sqlite", ".sqlite3", ".log"):
                    continue
                if sub.is_file():
                    rel = sub.relative_to(item)
                    rel_top = f"{name}/{rel.as_posix()}".lower()
                    if rel_top in _USER_DATA_EXACT or any(rel_top.startswith(p) for p in _USER_DATA_PREFIXES):
                        continue
                    if rel_top.startswith("config/api_keys.") and rel_top.endswith(".json"):
                        continue
                    if rel_top.startswith("config/voice_profile."):
                        continue
                    dest = target_sub / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(sub, dest)
                    copied += 1
        elif item.is_file() and item.suffix not in (".pyc", ".pyo"):
            shutil.copy2(item, dst / name)
            copied += 1

    # Ensure skeleton writable directories & package __init__.py exist without overwriting user files
    for pkg in ("config", "memory", "providers/voices"):
        (dst / pkg).mkdir(parents=True, exist_ok=True)
    for init_rel in ("config/__init__.py", "memory/__init__.py", "providers/voices/.gitkeep"):
        s_init = src / init_rel
        d_init = dst / init_rel
        if s_init.is_file() and not d_init.exists():
            shutil.copy2(s_init, d_init)
    ico_src = src / "config" / "jarvis.ico"
    ico_dst = dst / "config" / "jarvis.ico"
    if ico_src.is_file() and not ico_dst.exists():
        shutil.copy2(ico_src, ico_dst)
    return copied


def install_to_standard_location(
    source_dir: Path | None = None,
    *,
    target_dir: Path | None = None,
    create_shortcuts: bool = True,
    owner: str = "",
) -> tuple[bool, Path, str]:
    """Install Slighty cleanly into Program Files\\Slighty (or custom target_dir)."""
    src = Path(source_dir or BASE_DIR).resolve()
    dst = Path(target_dir or get_standard_install_dir()).resolve()
    if not (src / "main.py").is_file():
        return False, dst, f"Not a valid Slighty folder: {src}"

    try:
        if src != dst:
            _copy_app_tree(src, dst)
        _grant_user_write_acl(dst, owner=owner)
        _register_windows_app(dst)
    except PermissionError as exc:
        return False, dst, f"Administrator permission required to install into {dst}: {exc}"

    if create_shortcuts:
        ok, sc_msg = create_desktop_shortcut(dst)
        if not ok:
            return True, dst, f"Installed to {dst} (shortcut note: {sc_msg})"
    return True, dst, f"Installed to {dst} with Desktop & Start Menu shortcuts."


def _read_version_hint(folder: Path) -> str:
    for rel, pat in (
        ("core/updater.py", r'CURRENT_VERSION\s*=\s*"([^"]+)"'),
        ("gui/theme.py", r'APP_VERSION\s*=\s*"([^"]+)"'),
    ):
        p = folder / rel
        if p.is_file():
            try:
                m = re.search(pat, p.read_text(encoding="utf-8", errors="ignore"))
                if m:
                    return m.group(1)
            except Exception:
                pass
    return "older"


def inspect_install(folder: Path) -> dict | None:
    """Return metadata about an older Slighty folder if it contains user data."""
    p = Path(folder).resolve()
    if not p.is_dir():
        return None
    mem_dir = p / "memory"
    cfg_dir = p / "config"
    lt_file = mem_dir / "long_term.json"
    routines_file = mem_dir / "routines.json"
    dbs = list(mem_dir.glob("*.db")) if mem_dir.is_dir() else []
    api_file = cfg_dir / "api_keys.json"
    cfg_file = cfg_dir / "config.json"
    voice_prof = cfg_dir / "voice_profile.npz"
    reports_dir = p / "reports"
    voices_dir = p / "providers" / "voices"

    has_memory = lt_file.is_file() or routines_file.is_file() or bool(dbs)
    has_config = api_file.is_file() or cfg_file.is_file()
    has_voice = voice_prof.is_file()
    has_reports = reports_dir.is_dir() and any(reports_dir.iterdir())
    has_voices = voices_dir.is_dir() and any(voices_dir.glob("*.onnx"))

    if not (has_memory or has_config or has_voice or has_reports or has_voices):
        return None

    fact_count = 0
    if lt_file.is_file():
        try:
            lt = json.loads(lt_file.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(lt, dict):
                for v in lt.values():
                    if isinstance(v, list):
                        fact_count += len(v)
                    elif isinstance(v, dict):
                        fact_count += len(v)
        except Exception:
            pass

    return {
        "path": str(p),
        "name": p.name,
        "version": _read_version_hint(p),
        "has_memory": has_memory,
        "memory_items": fact_count,
        "has_config": has_config,
        "has_voice": has_voice,
        "has_reports": has_reports,
        "has_voices": has_voices,
    }


def discover_older_installs(current_dir: Path | None = None) -> list[dict]:
    """Find other Slighty folders containing memories or config (read-only scan)."""
    cur = Path(current_dir or BASE_DIR).resolve()
    home = Path.home()
    roots_to_scan = [
        home / "Desktop",
        home / "Downloads",
        home / "Documents",
        home / ".gemini" / "antigravity" / "scratch",
        get_legacy_local_install_dir().parent,
        get_standard_install_dir().parent,
    ]
    candidates: list[Path] = []
    seen: set[Path] = {cur}

    def _add(p: Path) -> None:
        try:
            rp = p.resolve()
        except Exception:
            return
        if rp not in seen and rp.is_dir():
            seen.add(rp)
            candidates.append(rp)

    for root in roots_to_scan:
        if not root.is_dir():
            continue
        try:
            for child in root.iterdir():
                if not child.is_dir():
                    continue
                low = child.name.lower()
                if "slighty" in low or "jarvis" in low or (child / "memory" / "long_term.json").is_file():
                    _add(child)
                    try:
                        for sub in child.iterdir():
                            if sub.is_dir() and ("slighty" in sub.name.lower() or (sub / "main.py").is_file()):
                                _add(sub)
                    except Exception:
                        pass
        except Exception:
            pass

    found: list[dict] = []
    for cand in candidates:
        info = inspect_install(cand)
        if info is not None:
            found.append(info)
    return found


def _merge_long_term(src_path: Path, dst_path: Path) -> bool:
    try:
        src_data = json.loads(src_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return False
    if not isinstance(src_data, dict):
        return False
    dst_data: dict = {}
    if dst_path.is_file():
        try:
            loaded = json.loads(dst_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(loaded, dict):
                dst_data = loaded
        except Exception:
            dst_data = {}

    merged = dict(dst_data)
    for k, v in src_data.items():
        if isinstance(v, list):
            existing = list(merged.get(k) or []) if isinstance(merged.get(k), list) else []
            for item in v:
                if item not in existing:
                    existing.append(item)
            merged[k] = existing
        elif isinstance(v, dict):
            existing_d = dict(merged.get(k) or {}) if isinstance(merged.get(k), dict) else {}
            for sk, sv in v.items():
                existing_d.setdefault(sk, sv)
            merged[k] = existing_d
        else:
            merged.setdefault(k, v)

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
    return True


def import_memory_from_dir(
    source_dir: Path | str,
    target_dir: Path | str | None = None,
    *,
    include_memory: bool = True,
    include_config: bool = True,
    include_voice_profile: bool = True,
    include_extras: bool = True,
) -> tuple[bool, str]:
    """Non-destructively copy & merge memories/config from `source_dir` into `target_dir`.

    Never deletes, renames, or modifies any file in `source_dir`.
    """
    src = Path(source_dir).resolve()
    dst = Path(target_dir or BASE_DIR).resolve()
    if not src.is_dir():
        return False, f"Source folder does not exist: {src}"
    if src == dst:
        return False, "Source folder is the current Slighty folder."

    imported: list[str] = []

    if include_memory and (src / "memory").is_dir():
        (dst / "memory").mkdir(parents=True, exist_ok=True)
        lt_src = src / "memory" / "long_term.json"
        if lt_src.is_file() and _merge_long_term(lt_src, dst / "memory" / "long_term.json"):
            imported.append("long_term.json")

        for item in (src / "memory").iterdir():
            if item.name in ("__pycache__", "__init__.py", "config_manager.py", "memory_manager.py", "long_term.json"):
                continue
            dest = dst / "memory" / item.name
            if item.is_file():
                if item.suffix == ".json" and not dest.exists():
                    shutil.copy2(item, dest)
                    imported.append(item.name)
                elif item.suffix in (".db", ".sqlite", ".sqlite3") or item.name == "routines.json":
                    if not dest.exists() or dest.stat().st_size == 0:
                        shutil.copy2(item, dest)
                        imported.append(item.name)
            elif item.is_dir() and item.name == "tasks":
                shutil.copytree(item, dest, dirs_exist_ok=True)
                imported.append("tasks/")

    if include_config and (src / "config").is_dir():
        (dst / "config").mkdir(parents=True, exist_ok=True)
        for cfg_name in ("api_keys.json", "config.json"):
            s_cfg = src / "config" / cfg_name
            d_cfg = dst / "config" / cfg_name
            if not s_cfg.is_file():
                continue
            if cfg_name == "api_keys.json" and d_cfg.is_file():
                # Non-destructively fill keys missing in current config
                try:
                    cur = json.loads(d_cfg.read_text(encoding="utf-8", errors="ignore"))
                    old = json.loads(s_cfg.read_text(encoding="utf-8", errors="ignore"))
                    if isinstance(cur, dict) and isinstance(old, dict):
                        for k, v in old.items():
                            if k not in cur or cur[k] in ("", None, {}):
                                cur[k] = v
                        d_cfg.write_text(json.dumps(cur, indent=2, ensure_ascii=False), encoding="utf-8")
                        imported.append(cfg_name)
                        continue
                except Exception:
                    pass
            shutil.copy2(s_cfg, d_cfg)
            imported.append(cfg_name)

    if include_voice_profile and (src / "config").is_dir():
        (dst / "config").mkdir(parents=True, exist_ok=True)
        for vp in (src / "config").glob("voice_profile.*"):
            if vp.is_file():
                shutil.copy2(vp, dst / "config" / vp.name)
                imported.append(vp.name)

    if include_extras:
        if (src / "reports").is_dir():
            shutil.copytree(src / "reports", dst / "reports", dirs_exist_ok=True)
            imported.append("reports/")
        if (src / "providers" / "voices").is_dir():
            (dst / "providers" / "voices").mkdir(parents=True, exist_ok=True)
            for vf in (src / "providers" / "voices").glob("*.onnx*"):
                if vf.is_file():
                    shutil.copy2(vf, dst / "providers" / "voices" / vf.name)
                    imported.append(vf.name)

    if not imported:
        return False, "No memory, settings, or voice profile files were found to import from that folder."
    return True, f"Imported ({', '.join(imported[:8])}) without altering the old folder."


def main() -> int:
    import argparse
    p = argparse.ArgumentParser(description="Slighty Windows Installer Helper")
    p.add_argument("--install", action="store_true", help="Install Slighty to Program Files and create shortcuts")
    p.add_argument("--uninstall", action="store_true", help="Uninstall Slighty cleanly from this PC")
    p.add_argument("--uninstall-gui", action="store_true", help="Open graphical Uninstall confirmation dialog")
    p.add_argument("--purge-data", action="store_true", help="When uninstalling, do not keep a backup of personal data")
    p.add_argument("--shortcut", action="store_true", help="Create Desktop & Start Menu shortcuts only")
    p.add_argument("--check-deps", action="store_true", help="Exit 0 if dependencies match requirements.txt")
    p.add_argument("--mark-deps", action="store_true", help="Write dependency stamp file in target dir")
    p.add_argument("--print-dir", action="store_true", help="Print the target install directory")
    p.add_argument("--source", type=str, default="", help="Source app directory")
    p.add_argument("--target", type=str, default="", help="Target install directory")
    p.add_argument("--owner", type=str, default="", help="Windows username granted write access inside Program Files")
    p.add_argument("--no-shortcuts", action="store_true", help="Skip shortcut creation during --install")
    args = p.parse_args()
    src = Path(args.source).resolve() if args.source else BASE_DIR
    dst = Path(args.target).resolve() if args.target else get_standard_install_dir()
    if args.print_dir:
        print(str(dst))
        return 0
    if args.check_deps:
        return 0 if deps_up_to_date(src, dst) else 1
    if args.mark_deps:
        mark_deps_installed(src, dst)
        return 0
    if args.uninstall_gui:
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))
        from gui.uninstall_panel import run_standalone_uninstall
        return run_standalone_uninstall(target_dir=dst)
    if args.uninstall:
        ok, msg = uninstall_application(dst, keep_user_data=not args.purge_data)
        print(msg)
        return 0 if ok else 1
    if args.install:
        ok, final_dst, msg = install_to_standard_location(
            src,
            target_dir=dst,
            create_shortcuts=not args.no_shortcuts,
            owner=args.owner,
        )
        print(msg)
        return 0 if ok else 1
    if args.shortcut:
        ok, msg = create_desktop_shortcut(dst)
        print(msg)
        return 0 if ok else 1
    print(f"Standard install dir: {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
