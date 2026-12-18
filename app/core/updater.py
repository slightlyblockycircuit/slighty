"""Slighty V0.2.1 — GitHub release checker & personal-data-preserving auto-updater."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

CURRENT_VERSION = "0.2.1"
REPO_SLUG = "slightlyblockycircuit/slighty"
API_RELEASE_URL = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"
API_TAGS_URL = f"https://api.github.com/repos/{REPO_SLUG}/tags?per_page=10"

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent

# Directories and files belonging to the user that an update MUST NEVER overwrite.
PRESERVED_PREFIXES = (
    "memory/",
    "reports/",
    "providers/voices/",
    ".git/",
    "__pycache__/",
)
PRESERVED_EXACT = {
    "config/api_keys.json",
    "config/config.json",
    "config/voice_profile.npz",
    "config/voice_profile.json",
    "crash_log.txt",
}


@dataclass
class UpdateInfo:
    available: bool
    current_version: str
    latest_version: str
    release_name: str = ""
    notes: str = ""
    zip_url: str = ""
    html_url: str = ""
    error: str = ""


def parse_version(tag: str) -> tuple[int, ...]:
    cleaned = re.sub(r"^[vV]\s*", "", str(tag or "").strip())
    nums = [int(n) for n in re.findall(r"\d+", cleaned)]
    if not nums:
        return (0, 0, 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def is_newer(remote_tag: str, current: str = CURRENT_VERSION) -> bool:
    r = list(parse_version(remote_tag))
    c = list(parse_version(current))
    n = max(len(r), len(c))
    r.extend([0] * (n - len(r)))
    c.extend([0] * (n - len(c)))
    return tuple(r) > tuple(c)


def _fetch_json(url: str, timeout: float = 8.0):
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"Slighty/{CURRENT_VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def check_for_updates(timeout: float = 8.0, current: str = CURRENT_VERSION) -> UpdateInfo:
    """Query GitHub releases (or tags) for a version newer than `current`."""
    try:
        data = _fetch_json(API_RELEASE_URL, timeout=timeout)
        tag = str(data.get("tag_name") or "").strip()
        if tag:
            return UpdateInfo(
                available=is_newer(tag, current),
                current_version=current,
                latest_version=tag.lstrip("vV"),
                release_name=str(data.get("name") or tag),
                notes=str(data.get("body") or "").strip(),
                zip_url=str(data.get("zipball_url") or ""),
                html_url=str(data.get("html_url") or f"https://github.com/{REPO_SLUG}/releases"),
            )
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            return UpdateInfo(False, current, current, error=f"GitHub HTTP {exc.code}")
    except Exception as exc:
        return UpdateInfo(False, current, current, error=f"Update check failed: {exc}")

    # Fallback: check repository tags if no formal GitHub Release exists yet
    try:
        tags = _fetch_json(API_TAGS_URL, timeout=timeout)
        if isinstance(tags, list) and tags:
            best = max(tags, key=lambda t: parse_version(t.get("name", "")))
            tag = str(best.get("name") or "").strip()
            if tag:
                return UpdateInfo(
                    available=is_newer(tag, current),
                    current_version=current,
                    latest_version=tag.lstrip("vV"),
                    release_name=tag,
                    notes="Tagged release on GitHub.",
                    zip_url=str(best.get("zipball_url") or f"https://api.github.com/repos/{REPO_SLUG}/zipball/{tag}"),
                    html_url=f"https://github.com/{REPO_SLUG}/releases/tag/{tag}",
                )
        return UpdateInfo(False, current, current, release_name=f"v{current}")
    except Exception as exc:
        return UpdateInfo(False, current, current, error=f"Update check failed: {exc}")


def _is_preserved(rel_posix: str) -> bool:
    rel_low = rel_posix.lower().lstrip("/")
    if rel_low in PRESERVED_EXACT:
        return True
    if rel_low.startswith("config/api_keys.json"):
        return True
    for pref in PRESERVED_PREFIXES:
        if rel_low.startswith(pref):
            return True
    return False


def _file_sha256(path: Path) -> str:
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def apply_update(
    zip_url: str,
    progress_cb: Optional[Callable[[str, int], None]] = None,
    app_dir: Optional[Path] = None,
    install_deps: bool = True,
) -> tuple[bool, str]:
    """Download `zip_url` and overlay code files onto `app_dir` while preserving all personal data."""
    target_root = Path(app_dir or BASE_DIR).resolve()
    if not zip_url:
        return False, "No download URL provided for update."

    def _prog(msg: str, pct: int) -> None:
        if progress_cb is not None:
            try:
                progress_cb(msg, pct)
            except Exception:
                pass

    tmp_dir = Path(tempfile.mkdtemp(prefix="slighty_update_"))
    try:
        _prog("Downloading update package...", 15)
        zip_path = tmp_dir / "release.zip"
        if Path(zip_url).is_file():
            shutil.copyfile(zip_url, zip_path)
        else:
            req = urllib.request.Request(zip_url, headers={"User-Agent": f"Slighty/{CURRENT_VERSION}"})
            with urllib.request.urlopen(req, timeout=90) as resp, zip_path.open("wb") as fh:
                shutil.copyfileobj(resp, fh)

        _prog("Extracting update archive...", 40)
        extract_dir = tmp_dir / "extracted"
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_dir)

        entries = [p for p in extract_dir.iterdir() if p.is_dir()]
        src_root = entries[0] if len(entries) == 1 else extract_dir
        if not (src_root / "main.py").exists() and (src_root / "app" / "main.py").is_file():
            src_root = src_root / "app"
        if not (src_root / "main.py").exists():
            return False, "Downloaded archive does not look like a valid Slighty release."

        old_req_hash = _file_sha256(target_root / "requirements.txt")

        _prog("Backing up personal config & memories...", 55)
        backup_dir = tmp_dir / "user_backup"
        for rel in ("config", "memory", "reports", "providers/voices"):
            src_sub = target_root / rel
            if src_sub.exists():
                shutil.copytree(src_sub, backup_dir / rel, dirs_exist_ok=True)

        _prog("Applying new Slighty version (preserving user files)...", 72)
        updated_files = 0
        for item in src_root.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(src_root)
            rel_posix = rel.as_posix()
            if _is_preserved(rel_posix):
                continue
            dest = target_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dest)
            updated_files += 1

        # Guarantee preserved user directories/files remain intact
        for rel in ("config", "memory", "reports", "providers/voices"):
            bak_sub = backup_dir / rel
            if bak_sub.exists():
                shutil.copytree(bak_sub, target_root / rel, dirs_exist_ok=True)

        new_req_hash = _file_sha256(target_root / "requirements.txt")
        if install_deps and new_req_hash and new_req_hash != old_req_hash:
            _prog("Updating Python dependencies...", 88)
            try:
                kw = {"cwd": str(target_root), "capture_output": True, "timeout": 180}
                if sys.platform == "win32":
                    kw["creationflags"] = subprocess.CREATE_NO_WINDOW
                subprocess.run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"], **kw)
            except Exception:
                pass

        _prog("Update complete!", 100)
        return True, f"Updated {updated_files} file(s); personal data, memories, and voice profile preserved."
    except Exception as exc:
        return False, f"Update failed: {exc}"
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def restart_application(app_dir: Optional[Path] = None) -> None:
    """Spawn a fresh Slighty process and terminate the current one."""
    root = Path(app_dir or BASE_DIR).resolve()
    entry = root / "main.py"
    exe = Path(sys.executable)
    if sys.platform == "win32":
        pythonw = exe.with_name("pythonw.exe")
        runner = str(pythonw if pythonw.exists() else exe)
        subprocess.Popen(
            [runner, str(entry)],
            cwd=str(root),
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
        )
    else:
        subprocess.Popen([str(exe), str(entry)], cwd=str(root), start_new_session=True, close_fds=True)
    os._exit(0)
