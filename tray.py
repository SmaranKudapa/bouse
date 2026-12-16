"""
bouse as a background app with a tray icon (what bouse.exe runs).

First launch: it turns on "Start when I log in" and opens a page showing the
QR code. After that it just sits in the tray. Click the icon for the QR code
again, to turn auto-start off, or to quit.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import server

APP_NAME = "bouse"
PORT = 8765


# --------------------------------------------------------------------------- #
# Start when I log in
# --------------------------------------------------------------------------- #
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
                cmd = " ".join(f'"{part}"' for part in _launch_command())
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except OSError:
                    pass
    elif sys.platform == "darwin":
        p = _plist()
        if on:
            args = "".join(f"<string>{a}</string>" for a in _launch_command())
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
    if just_updated:
        updates.clean_up_after_update()
        for _ in range(20):  # wait for the old version to let go of the port
            if not already_running():
                break
            time.sleep(0.5)
    elif already_running():  # double-clicked again: just show the QR code
        open_connect_page()
        return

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
        threading.Timer(1.0, open_connect_page).start()

    import pystray
    from PIL import Image

    # ---- updates ---------------------------------------------------------- #
    upd = {"state": "dev" if VERSION == "dev" else "checking", "latest": None}

    def status_text(_item=None) -> str:
        return {
            "dev": "Running from source",
            "checking": "Checking for updates…",
            "current": "Up to date",
            "available": f"Update to {upd['latest']}",
            "installing": f"Updating to {upd['latest']}…",
            "error": "Couldn't check for updates (click to retry)",
            "failed": "Update failed: click to download it yourself",
        }[upd["state"]]

    def refresh(icon) -> None:
        icon.title = f"bouse {VERSION}" + (f" · update to {upd['latest']} available" if upd["state"] == "available" else "")
        icon.update_menu()

    def check(icon, notify: bool = False) -> None:
        if VERSION == "dev":
            return
        upd["state"] = "checking"; refresh(icon)
        try:
            info = updates.latest()
            upd["latest"] = info.get("version")
            was = upd["state"]
            upd["state"] = "available" if updates.is_newer(upd["latest"]) else "current"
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
            webbrowser.open(updates.EXE_URL)

    def install(icon) -> None:
        try:
            new_exe = updates.download_new_exe()
            loop.call_soon_threadsafe(stop.set)   # free the port for the new version
            server_thread.join(timeout=5)
            updates.swap_and_restart(new_exe)
            icon.stop()
        except Exception:
            logging.exception("Update failed")
            upd["state"] = "failed"; refresh(icon)

    # ---- menu ----------------------------------------------------------- #
    def toggle_autostart(icon, item) -> None:
        set_autostart(not autostart_enabled())

    def quit_app(icon, item) -> None:
        loop.call_soon_threadsafe(stop.set)
        icon.stop()

    image = Image.open(server.STATIC / "icon-512.png").resize((64, 64))
    menu = pystray.Menu(
        pystray.MenuItem("Connect a phone…", lambda i, _: open_connect_page(), default=True),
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

    icon.run(setup=setup)


if __name__ == "__main__":
    main()
