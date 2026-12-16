"""
Checking for, and installing, a newer bouse.exe.

Every build publishes bouse.exe plus version.json to the "latest" GitHub
release. The tray app compares that with its own version and, if asked,
swaps itself for the new exe and restarts.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from version import VERSION

REPO = "SmaranKudapa/bouse"
VERSION_URL = f"https://github.com/{REPO}/releases/latest/download/version.json"
EXE_URL = f"https://github.com/{REPO}/releases/latest/download/bouse.exe"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"


def _parse(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in v.strip().lstrip("v").split("."))
    except ValueError:
        return ()


def latest() -> dict:
    """{'version': '1.23', ...} from the newest release. Raises on failure."""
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


def download_new_exe() -> Path:
    """Download the newest bouse.exe next to the running one."""
    exe = Path(sys.executable)
    tmp = exe.with_name("bouse.new.exe")
    req = urllib.request.Request(EXE_URL, headers={"User-Agent": "bouse-updater"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 16):
            f.write(chunk)
    with open(tmp, "rb") as f:
        if f.read(2) != b"MZ" or tmp.stat().st_size < 1_000_000:  # not a Windows program
            tmp.unlink(missing_ok=True)
            raise RuntimeError("the download didn't look like bouse.exe")
    return tmp


def swap_and_restart(new_exe: Path) -> None:
    """Windows won't overwrite a running exe, but it will rename one: move the
    old exe aside, put the new one in its place, and start it."""
    exe = Path(sys.executable)
    old = exe.with_name("bouse.old.exe")
    old.unlink(missing_ok=True)
    os.replace(exe, old)
    os.replace(new_exe, exe)
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(exe), "--updated"], creationflags=flags, close_fds=True)


def clean_up_after_update() -> None:
    """Called at startup: remove the previous exe left behind by an update."""
    if not getattr(sys, "frozen", False):
        return
    old = Path(sys.executable).with_name("bouse.old.exe")
    for _ in range(20):  # the old process may take a moment to exit
        try:
            old.unlink(missing_ok=True)
            return
        except OSError:
            time.sleep(0.5)
