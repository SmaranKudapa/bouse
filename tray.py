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

    if already_running():  # double-clicked again: just show the QR code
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

    threading.Thread(target=run, daemon=True).start()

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

    def toggle_autostart(icon, item) -> None:
        set_autostart(not autostart_enabled())

    def quit_app(icon, item) -> None:
        loop.call_soon_threadsafe(stop.set)
        icon.stop()

    image = Image.open(server.STATIC / "icon-512.png").resize((64, 64))
    menu = pystray.Menu(
        pystray.MenuItem("Connect a phone…", lambda i, _: open_connect_page(), default=True),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Start when I log in", toggle_autostart, checked=lambda _: autostart_enabled()),
        pystray.MenuItem("Quit bouse", quit_app),
    )
    icon = pystray.Icon(APP_NAME, image, "bouse: your phone is a mouse", menu)
    def setup(icon) -> None:
        icon.visible = True
        if first_run:
            try:
                icon.notify("bouse is running. Scan the QR code to connect your phone.", "bouse")
            except Exception:
                pass

    icon.run(setup=setup)


if __name__ == "__main__":
    main()
