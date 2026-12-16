"""
Checking for, and installing, a newer bouse.

Every build publishes bouse-<version>.exe and version.json to the "latest"
GitHub release (plus a plain bouse.exe, so older copies can still update).
The tray app compares version.json with its own version and, if asked,
downloads the new exe next to itself under its versioned name, starts it,
and lets it remove the old one.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from version import VERSION

REPO = "SmaranKudapa/bouse"
BASE = f"https://github.com/{REPO}/releases/latest/download"
VERSION_URL = f"{BASE}/version.json"
EXE_URL = f"{BASE}/bouse.exe"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"


def _parse(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in v.strip().lstrip("v").split("."))
    except ValueError:
        return ()


def latest() -> dict:
    """{'version': '1.23', 'file': 'bouse-1.23.exe', ...} from the newest release. Raises on failure."""
    req = urllib.request.Request(VERSION_URL, headers={"User-Agent": "bouse-updater", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def is_newer(remote: str, local: str = VERSION) -> bool:
    if local == "dev":
        return False
    r, l = _parse(remote), _parse(local)
    return bool(r and l and r > l)


def can_self_update() -> bool:
    return getattr(sys, "frozen", False) and sys.platform == "win32"


def download(info: dict, progress=None) -> Path:
    """Download the new version next to the running one, named with its version."""
    version = info["version"]
    name = info.get("file") or f"bouse-{version}.exe"
    dest = Path(sys.executable).with_name(name)
    part = dest.with_suffix(".download")
    req = urllib.request.Request(f"{BASE}/{name}", headers={"User-Agent": "bouse-updater"})
    with urllib.request.urlopen(req, timeout=120) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)
    with open(part, "rb") as f:
        if f.read(2) != b"MZ" or part.stat().st_size < 1_000_000:  # not a Windows program
            part.unlink(missing_ok=True)
            raise RuntimeError("the download didn't look like bouse")
    part.replace(dest)
    return dest


def launch(new_exe: Path) -> None:
    """Start the new version and tell it which old file to clean up."""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(new_exe), "--updated", "--old", sys.executable], creationflags=flags, close_fds=True)


def remove_old_version(argv: list[str]) -> None:
    """Called at startup after an update: delete the previous exe."""
    if "--old" not in argv:
        return
    try:
        old = Path(argv[argv.index("--old") + 1])
    except IndexError:
        return
    if not old.exists() or old.resolve() == Path(sys.executable).resolve():
        return
    for _ in range(30):  # the old version may take a moment to exit
        try:
            old.unlink()
            return
        except OSError:
            time.sleep(0.5)
