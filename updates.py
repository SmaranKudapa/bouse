"""
Checking for, and installing, a newer bouse.

Every build publishes bouse-<version>.exe and version.json to the "latest"
GitHub release (plus a plain bouse.exe, so older copies can still update).
The tray app compares version.json with its own version and, if asked,
downloads the new exe next to itself under its versioned name, starts it,
and lets it remove the old one.

On a Mac, version.json also names a .dmg for each kind of Mac. The app
downloads it, copies the new bouse.app out of it, and a tiny script swaps
it in for the old one (same place, same name) once the old one has quit.
"""

from __future__ import annotations

import json
import os
import platform
import shlex
import shutil
import subprocess
import tempfile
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


def app_bundle() -> Path | None:
    """The bouse.app this copy runs from (Mac)."""
    for parent in Path(sys.executable).resolve().parents:
        if parent.suffix == ".app":
            return parent
    return None


def asset_for_this_machine(info: dict) -> str | None:
    """The file in the release that this computer should install, if there is one."""
    if sys.platform == "darwin":
        arch = "arm64" if platform.machine() == "arm64" else "x86_64"
        return (info.get("mac") or {}).get(arch)
    return info.get("file") or f"bouse-{info['version']}.exe"


def can_self_update() -> bool:
    if not getattr(sys, "frozen", False):
        return False
    if sys.platform == "win32":
        return True
    if sys.platform == "darwin":
        app = app_bundle()
        # Opened straight from the .dmg or Downloads (macOS runs those from a
        # read-only copy): updating needs bouse in Applications.
        return bool(app and "AppTranslocation" not in str(app) and not str(app).startswith("/Volumes/")
                    and os.access(app.parent, os.W_OK))
    return False


def _fetch(name: str, dest: Path, progress=None) -> None:
    req = urllib.request.Request(f"{BASE}/{name}", headers={"User-Agent": "bouse-updater"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)


def download(info: dict, progress=None) -> Path:
    """Download the new version next to the running one, named with its version."""
    if sys.platform == "darwin":
        return _download_mac(info, progress)
    version = info["version"]
    name = info.get("file") or f"bouse-{version}.exe"
    dest = Path(sys.executable).with_name(name)
    part = dest.with_suffix(".download")
    _fetch(name, part, progress)
    with open(part, "rb") as f:
        if f.read(2) != b"MZ" or part.stat().st_size < 1_000_000:  # not a Windows program
            part.unlink(missing_ok=True)
            raise RuntimeError("the download didn't look like bouse")
    part.replace(dest)
    return dest


def _download_mac(info: dict, progress=None) -> Path:
    """Download the .dmg and copy the new bouse.app out of it, next to the old one."""
    name = asset_for_this_machine(info)
    if not name:
        raise RuntimeError("this release has no Mac version")
    old = app_bundle()
    work = Path(tempfile.mkdtemp(prefix=".bouse-update-", dir=old.parent))
    dmg, mnt = work / name, work / "mnt"
    try:
        _fetch(name, dmg, progress)
        mnt.mkdir()
        subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", str(mnt), str(dmg)],
                       check=True, capture_output=True, timeout=120)
        try:
            subprocess.run(["ditto", str(mnt / "bouse.app"), str(work / "bouse.app")], check=True, capture_output=True, timeout=300)
        finally:
            subprocess.run(["hdiutil", "detach", "-force", str(mnt)], capture_output=True, timeout=60)
        new = work / "bouse.app"
        if not (new / "Contents" / "MacOS" / "bouse").exists():
            raise RuntimeError("the download didn't look like bouse")
        dmg.unlink(missing_ok=True)
        return new
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


def launch(new_exe: Path) -> None:
    """Start the new version and tell it which old file to clean up."""
    if sys.platform == "darwin":
        old, work = app_bundle(), new_exe.parent
        q = shlex.quote
        # Waits for this copy to quit, swaps the apps, then opens the new one.
        script = (
            f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 0.2; done; "
            f"rm -rf {q(str(old) + '.old')}; "
            f"if mv {q(str(old))} {q(str(old) + '.old')}; then "
            f"if mv {q(str(new_exe))} {q(str(old))}; then rm -rf {q(str(old) + '.old')}; "
            f"else mv {q(str(old) + '.old')} {q(str(old))}; fi; fi; "
            f"rm -rf {q(str(work))}; "
            f"xattr -dr com.apple.quarantine {q(str(old))} 2>/dev/null; "
            f"open {q(str(old))} --args --updated"
        )
        subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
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
