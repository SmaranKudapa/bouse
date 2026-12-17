"""
bouse as a background app with a tray icon (what bouse.exe and bouse.app run).

First launch: it turns on "Start when I log in" and opens a page showing the
QR code. After that it just sits in the tray. Click the icon for the QR code
again, to turn auto-start off, or to quit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import macos
import server

APP_NAME = "bouse"
PORT = 8765


# --------------------------------------------------------------------------- #
# Start when I log in
# --------------------------------------------------------------------------- #
LOGIN_FLAG = "--login"  # started by Windows/macOS at login (so: don't pop up the QR page)


def _launch_command() -> list[str]:
    if server.FROZEN:
        return [sys.executable]
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw) if pythonw.exists() else sys.executable
    return [exe, str(Path(__file__).resolve())]


def autostart_enabled() -> bool:
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
                winreg.QueryValueEx(k, APP_NAME)
            return True
        except OSError:
            return False
    if sys.platform == "darwin":
        return _plist().exists()
    return False


def set_autostart(on: bool) -> None:
    if sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE) as k:
            if on:
                cmd = " ".join(f'"{part}"' for part in _launch_command() + [LOGIN_FLAG])
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except OSError:
                    pass
    elif sys.platform == "darwin":
        p = _plist()
        if on:
            args = "".join(f"<string>{a}</string>" for a in _launch_command() + [LOGIN_FLAG])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                f'<plist version="1.0"><dict><key>Label</key><string>com.bouse.app</string>'
                f"<key>ProgramArguments</key><array>{args}</array>"
                "<key>RunAtLoad</key><true/></dict></plist>\n"
            )
        elif p.exists():
            p.unlink()


def _plist() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / "com.bouse.app.plist"


# --------------------------------------------------------------------------- #
# The app
# --------------------------------------------------------------------------- #
def already_running() -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/connect", timeout=1)
        return True
    except Exception:
        return False


def running_version() -> str | None:
    """Version of the bouse already running, or None if it's too old to say."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/about", timeout=2) as r:
            return json.loads(r.read().decode()).get("version")
    except Exception:
        return None


def other_bouse_processes() -> list[tuple[int, str]]:
    """(pid, exe path) of other running bouse programs."""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True, timeout=10).stdout
        except Exception:
            return []
        found = []
        for line in out.splitlines():
            pid, _, path = line.strip().partition(" ")
            if path.strip().endswith(".app/Contents/MacOS/bouse") and pid.isdigit() and int(pid) != os.getpid():
                found.append((int(pid), path.strip()))
        return found
    if sys.platform != "win32":
        return []
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'bouse*.exe' } | "
          "Select-Object ProcessId, ExecutablePath | ConvertTo-Json -Compress")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        rows = json.loads(out) if out else []
    except Exception:
        return []
    if isinstance(rows, dict):
        rows = [rows]
    # Our own exe runs as two processes (a launcher and the app): skip both.
    mine = {os.getpid(), os.getppid()}
    me = os.path.normcase(os.path.abspath(sys.executable))
    found = []
    for r in rows:
        pid, path = r.get("ProcessId"), r.get("ExecutablePath") or ""
        if pid in mine or (path and os.path.normcase(os.path.abspath(path)) == me):
            continue
        found.append((pid, path))
    return found


def take_over_from_older() -> list[str]:
    """Close the older bouse that's running. Returns its exe path(s) to clean up."""
    old = other_bouse_processes()
    try:  # ask nicely first (bouse 1.19 and newer understand this)
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT}/quit", data=b"", method="POST"), timeout=2)
    except Exception:
        pass
    for _ in range(16):
        if not already_running():
            break
        time.sleep(0.5)
    if already_running():  # older versions don't know /quit: close them directly
        for pid, _ in old:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                try:
                    os.kill(pid, 15)
                except OSError:
                    pass
        for _ in range(20):
            if not already_running():
                break
            time.sleep(0.5)
    return sorted({p for _, p in old if p})


def remove_files_later(paths: list[str]) -> None:
    """Delete old bouse exes once their processes have fully exited (Windows;
    on a Mac the older copy is a whole app the user placed, so it stays)."""
    if sys.platform != "win32":
        return
    me = os.path.normcase(os.path.abspath(sys.executable))
    for p in paths:
        path = Path(p)
        if os.path.normcase(os.path.abspath(path)) == me or not path.name.lower().startswith("bouse"):
            continue
        for _ in range(30):
            try:
                path.unlink(missing_ok=True)
                logging.info("Removed the old version: %s", path)
                break
            except OSError:
                time.sleep(0.5)


def open_connect_page_when_ready() -> None:
    """Open the QR page as soon as the server answers (up to ~15 s)."""
    for _ in range(60):
        if already_running():
            break
        time.sleep(0.25)
    open_connect_page()


def open_connect_page() -> None:
    webbrowser.open(f"http://127.0.0.1:{PORT}/connect")


def main() -> None:
    log_path = server.DATA / "bouse.log"
    if sys.stdout is None or server.FROZEN:  # windowed app: no console to print to
        sys.stdout = sys.stderr = open(log_path, "a", buffering=1, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    for noisy in ("aiohttp.access", "aioice", "aiortc"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    import updates
    from version import VERSION
    just_updated = "--updated" in sys.argv
    restarted = "--restarted" in sys.argv  # Mac: reopened itself after getting permission
    replaced: list[str] = []
    if just_updated or restarted:
        for _ in range(20):  # wait for the old version to let go of the port
            if not already_running():
                break
            time.sleep(0.5)
    elif already_running():
        theirs = running_version()
        if VERSION != "dev" and (theirs is None or updates.is_newer(VERSION, theirs)):
            # A newer bouse was opened: replace the old one, tray icon and all.
            replaced = take_over_from_older()
            just_updated = True
        else:  # same version double-clicked again: just show the QR code
            open_connect_page()
            return

    # Keep start-at-login pointing at this copy (a new version lives at a new
    # path, bouse-<version>.exe) and marked as a login start.
    try:
        if autostart_enabled():
            set_autostart(True)
    except Exception:
        logging.exception("Couldn't update start-at-login")

    if just_updated:  # remove the old file
        threading.Thread(target=updates.remove_old_version, args=(sys.argv,), daemon=True).start()
        if replaced:
            threading.Thread(target=remove_files_later, args=(replaced,), daemon=True).start()

    bouse = server.Bouse(port=PORT)
    loop = asyncio.new_event_loop()
    stop = asyncio.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(bouse.run(stop))
        except Exception:
            logging.exception("bouse stopped")

    server_thread = threading.Thread(target=run, daemon=True)
    server_thread.start()

    first_run = not (server.DATA / ".bouse-started").exists()
    if first_run:
        (server.DATA / ".bouse-started").write_text("1")
        try:
            set_autostart(True)
        except Exception:
            logging.exception("Couldn't turn on start-at-login")
    # Show the QR page whenever bouse is opened by hand or has just updated:
    # not when it starts by itself at login, or restarts for a Mac permission.
    if first_run or just_updated or (LOGIN_FLAG not in sys.argv and not restarted):
        threading.Thread(target=open_connect_page_when_ready, daemon=True).start()

    import pystray
    from PIL import Image

    # ---- updates ---------------------------------------------------------- #
    upd = {"state": "dev" if VERSION == "dev" else "checking", "latest": None, "info": None, "pct": 0}

    def status_text(_item=None) -> str:
        return {
            "dev": "Running from source",
            "checking": "Checking for updates…",
            "current": "Up to date",
            "available": f"Update to {upd['latest']}",
            "installing": f"Downloading bouse {upd['latest']}… {upd['pct']}%",
            "error": "Couldn't check for updates (click to retry)",
            "failed": "Update failed: click to download it yourself",
        }[upd["state"]]

    def refresh(icon) -> None:
        macos.on_main(lambda: _refresh(icon))

    def _refresh(icon) -> None:
        icon.title = f"bouse {VERSION}" + (f" · update to {upd['latest']} available" if upd["state"] == "available" else "")
        icon.update_menu()

    def check(icon, notify: bool = False) -> None:
        if VERSION == "dev":
            return
        upd["state"] = "checking"; refresh(icon)
        try:
            info = updates.latest()
            upd["info"] = info
            upd["latest"] = info.get("version")
            was = upd["state"]
            newer = updates.is_newer(upd["latest"]) and updates.asset_for_this_machine(info)
            upd["state"] = "available" if newer else "current"
            if upd["state"] == "available" and notify:
                try:
                    icon.notify(f"bouse {upd['latest']} is available. Click the bouse icon to update.", "bouse")
                except Exception:
                    pass
        except Exception as e:
            logging.warning("Update check failed: %s", e)
            upd["state"] = "error"
        refresh(icon)

    def checker(icon) -> None:
        check(icon, notify=True)
        while True:
            time.sleep(6 * 3600)
            check(icon, notify=True)

    def on_status(icon, item) -> None:
        if upd["state"] == "available":
            if not updates.can_self_update():
                webbrowser.open(updates.RELEASES_PAGE)
                return
            upd["state"] = "installing"; refresh(icon)
            threading.Thread(target=install, args=(icon,), daemon=True).start()
        elif upd["state"] == "error":
            threading.Thread(target=check, args=(icon,), daemon=True).start()
        elif upd["state"] == "failed":
            webbrowser.open(updates.EXE_URL if sys.platform == "win32" else updates.RELEASES_PAGE)

    def install(icon) -> None:
        def progress(frac: float) -> None:
            pct = int(frac * 100)
            if pct != upd["pct"] and pct % 5 == 0:
                upd["pct"] = pct; refresh(icon)
        try:
            upd["pct"] = 0; refresh(icon)
            new_exe = updates.download(upd["info"], progress)  # saved as bouse-<version>.exe
            loop.call_soon_threadsafe(stop.set)                 # free the port for the new version
            server_thread.join(timeout=5)
            updates.launch(new_exe)
            macos.on_main(icon.stop)
        except Exception:
            logging.exception("Update failed")
            upd["state"] = "failed"; refresh(icon)

    # ---- menu ----------------------------------------------------------- #
    def toggle_autostart(icon, item) -> None:
        set_autostart(not autostart_enabled())

    def quit_app(icon, item) -> None:
        loop.call_soon_threadsafe(stop.set)
        icon.stop()

    def step_aside() -> None:  # a newer bouse is taking over
        loop.call_soon_threadsafe(stop.set)
        try:
            macos.on_main(icon.stop)
        except Exception:
            pass
    bouse.on_quit = step_aside

    # ---- Mac permissions ------------------------------------------------ #
    mac = sys.platform == "darwin"
    perm = {"control": macos.can_control(), "screen": macos.can_see_screen()}

    def allow_control(icon, item) -> None:
        macos.can_control(prompt=True)
        macos.open_settings(macos.ACCESSIBILITY_PANE)

    def allow_screen(icon, item) -> None:
        macos.ask_screen(force=True)
        macos.open_settings(macos.SCREEN_PANE)

    def restart() -> None:
        """macOS only applies a new permission fully to a fresh start."""
        loop.call_soon_threadsafe(stop.set)
        server_thread.join(timeout=5)
        app = updates.app_bundle()
        if app:
            subprocess.Popen(["open", "-n", str(app), "--args", "--restarted"])
        else:
            subprocess.Popen(_launch_command() + ["--restarted"])
        macos.on_main(icon.stop)

    def watch_permissions(icon) -> None:
        while True:
            time.sleep(2)
            now = {"control": macos.can_control(), "screen": macos.can_see_screen()}
            if now != perm:
                gained = [k for k in now if now[k] and not perm[k]]
                perm.update(now)
                refresh(icon)
                if gained:
                    logging.info("Permission granted (%s): restarting so it takes effect", ", ".join(gained))
                    restart()
                    return

    if mac:
        image = Image.open(server.STATIC / "menubar.png")
    else:
        image = Image.open(server.STATIC / "icon-512.png").resize((64, 64))
    menu = pystray.Menu(
        pystray.MenuItem("Connect a phone…", lambda i, _: open_connect_page(), default=True),
        pystray.MenuItem("Allow bouse to control this Mac…", allow_control, visible=lambda _: mac and not perm["control"]),
        pystray.MenuItem("Allow Live view to see the screen…", allow_screen, visible=lambda _: mac and not perm["screen"]),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(f"bouse {VERSION}", None, enabled=False),
        pystray.MenuItem(status_text, on_status,
                         enabled=lambda _: upd["state"] in ("available", "error", "failed")),
        pystray.MenuItem("Check for updates", lambda i, _: threading.Thread(target=check, args=(i,), daemon=True).start(),
                         visible=lambda _: VERSION != "dev"),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Start when I log in", toggle_autostart, checked=lambda _: autostart_enabled()),
        pystray.MenuItem("Quit bouse", quit_app),
    )
    icon = pystray.Icon(APP_NAME, image, f"bouse {VERSION}", menu)
    if mac:
        macos.use_template_icon(icon, server.STATIC / "menubar.png")

    def setup(icon) -> None:
        icon.visible = True
        if first_run:
            try:
                icon.notify("bouse is running. Scan the QR code to connect your phone.", "bouse")
            except Exception:
                pass
        elif just_updated:
            try:
                icon.notify(f"Updated to bouse {VERSION}.", "bouse")
            except Exception:
                pass
        threading.Thread(target=checker, args=(icon,), daemon=True).start()
        if mac:
            if not perm["control"]:
                macos.can_control(prompt=True)  # macOS's "bouse would like to control this computer" dialog
            threading.Thread(target=watch_permissions, args=(icon,), daemon=True).start()

    icon.run(setup=setup)


if __name__ == "__main__":
    main()
