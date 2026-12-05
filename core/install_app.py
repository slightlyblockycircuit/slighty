"""Slighty V0.1.9 — Windows dedicated app installer, shortcut creator, and non-destructive memory importer."""
from __future__ import annotations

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

# App code folders & root files copied when installing into the dedicated app folder.
_EXCLUDE_TOP = {".git", "__pycache__", ".venv", "venv", "env", "logs", "downloads", "screenshots", "memory", "config", "reports"}
_EXCLUDE_FILES = {"crash_log.txt"}


def get_standard_install_dir() -> Path:
    """Return the dedicated standard Windows app folder (%LOCALAPPDATA%\\Programs\\Slighty)."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else (Path.home() / "AppData" / "Local")
        return base / "Programs" / "Slighty"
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


def create_desktop_shortcut(app_dir: Path | None = None) -> tuple[bool, str]:
    """Create/refresh Desktop and Start Menu shortcuts pointing at `app_dir/main.py`."""
    if os.name != "nt":
        return False, "Windows shortcut creation only runs on Windows."
    root = Path(app_dir or BASE_DIR).resolve()
    launcher = root / "main.py"
    if not launcher.is_file():
        return False, f"main.py not found in {root}"

    desktop_lnk = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop" / "Slighty.lnk"
    start_dir = (
        Path(os.environ.get("APPDATA", str(Path.home())))
        / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Slighty"
    )
    start_dir.mkdir(parents=True, exist_ok=True)
    start_lnk = start_dir / "Slighty.lnk"
    pyw = _pythonw_exe()
    ico = _icon_path(root)
    icon_line = f'    $s.IconLocation = "{ico}"\n' if ico else ""

    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "$shell = New-Object -ComObject WScript.Shell\n"
        f"foreach ($path in @('{desktop_lnk}', '{start_lnk}')) {{\n"
        "    $s = $shell.CreateShortcut($path)\n"
        f"    $s.TargetPath = '{pyw}'\n"
        f"    $s.Arguments = '\"{launcher}\"'\n"
        f"    $s.WorkingDirectory = '{root}'\n"
        "    $s.WindowStyle = 1\n"
        "    $s.Description = 'Slighty AI Orchestrator'\n"
        + icon_line
        + "    $s.Save()\n"
        "}\n"
    )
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


def _register_windows_app(app_dir: Path) -> None:
    """Register Slighty in HKCU Installed Apps (no admin prompt required)."""
    if sys.platform != "win32":
        return
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Slighty"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as k:
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, "Slighty")
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, CURRENT_VERSION)
            winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, "slightlyblockycircuit")
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, str(app_dir))
            ico = _icon_path(app_dir)
            if ico:
                winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, ico)
            winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
    except Exception:
        pass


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
                if "__pycache__" in sub.parts or sub.suffix in (".pyc", ".pyo", ".onnx"):
                    continue
                if sub.is_file():
                    rel = sub.relative_to(item)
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
) -> tuple[bool, Path, str]:
    """Install Slighty cleanly into the dedicated Windows app directory."""
    src = Path(source_dir or BASE_DIR).resolve()
    dst = Path(target_dir or get_standard_install_dir()).resolve()
    if not (src / "main.py").is_file():
        return False, dst, f"Not a valid Slighty folder: {src}"

    if src != dst:
        _copy_app_tree(src, dst)

    _register_windows_app(dst)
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
    p.add_argument("--install", action="store_true", help="Install Slighty to standard folder and create shortcuts")
    p.add_argument("--shortcut", action="store_true", help="Create Desktop & Start Menu shortcuts only")
    args = p.parse_args()
    if args.install:
        ok, dst, msg = install_to_standard_location()
        print(msg)
        return 0 if ok else 1
    if args.shortcut:
        ok, msg = create_desktop_shortcut()
        print(msg)
        return 0 if ok else 1
    print(f"Standard install dir: {get_standard_install_dir()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
