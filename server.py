#!/usr/bin/env python3
"""
bouse: use your phone as a trackpad for this computer, over Wi-Fi.

Run this on the laptop, then open the printed address in Safari on your phone
(or scan the QR code). Both devices need to be on the same network.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import os
import secrets
import socket
import sys
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from version import VERSION

HERE = Path(__file__).resolve().parent
FROZEN = getattr(sys, "frozen", False)  # running as the packaged bouse.exe
STATIC = (Path(getattr(sys, "_MEIPASS", HERE)) if FROZEN else HERE) / "static"
if FROZEN and sys.platform == "darwin":
    DATA = Path.home() / "Library" / "Application Support" / "bouse"
    DATA.mkdir(parents=True, exist_ok=True)
elif FROZEN:
    DATA = Path(os.environ.get("APPDATA") or Path.home()) / "bouse"
    DATA.mkdir(parents=True, exist_ok=True)
else:
    DATA = HERE
CODE_FILE = DATA / ".bouse-code"
CERT_DIR = DATA / ".bouse-certs"
KEY_FILE = DATA / ".bouse-cloud-key"

# Pairing brute-force protection: this many wrong codes per IP per window.
MAX_FAILS = 5
FAIL_WINDOW = 60.0  # seconds

# Hard limits on what a single message can do.
MAX_MOVE = 4000  # pixels per message
MAX_SCROLL = 50  # notches per message
MAX_TEXT = 500  # characters per message

log = logging.getLogger("bouse")


# --------------------------------------------------------------------------- #
# Network helpers
# --------------------------------------------------------------------------- #
def local_ips() -> list[str]:
    """Best guess at this machine's LAN IPv4 addresses, most likely first."""
    ips: list[str] = []
    try:
        # Connecting a UDP socket sends no packets; it just makes the OS pick
        # the interface it would use to reach the internet.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except socket.gaierror:
        pass
    return ips or ["127.0.0.1"]


def print_qr(url: str) -> None:
    try:
        import qrcode
    except ImportError:
        return
    try:
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except (UnicodeEncodeError, OSError):
        # Old Windows consoles can't draw the block characters. The URL is
        # printed anyway, so just skip the QR.
        print("  (QR code skipped: this terminal can't draw it. Try Windows Terminal.)")


def load_code(new: bool, fixed: str | None) -> str:
    if fixed:
        return fixed
    if not new and CODE_FILE.exists():
        code = CODE_FILE.read_text().strip()
        if code.isdigit() and len(code) == 4:
            return code
    code = f"{secrets.randbelow(10_000):04d}"
    try:
        CODE_FILE.write_text(code)
    except OSError:
        pass
    return code


# --------------------------------------------------------------------------- #
# Input control
# --------------------------------------------------------------------------- #
class _WinPointer:
    """Moves the Windows pointer with SendInput, i.e. as real mouse input.

    Setting the cursor position directly (what pynput does) teleports it
    without any mouse-move event, so things that react to the mouse, like an
    auto-hidden taskbar sliding up when you touch the bottom edge, never
    notice. Absolute SendInput moves look exactly like a physical mouse and
    skip Windows' pointer acceleration, so bouse's own feel is kept."""

    MOVE, VIRTUALDESK, ABSOLUTE = 0x0001, 0x4000, 0x8000

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        class KEYBDINPUT(ctypes.Structure):  # only here so the union has the right size
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _U)]

        self.ctypes, self.wintypes, self.INPUT = ctypes, wintypes, INPUT
        self.user32 = ctypes.windll.user32

    def desktop(self) -> tuple[int, int, int, int]:
        m = self.user32.GetSystemMetrics  # the whole desktop, across all monitors
        return m(76), m(77), max(1, m(78)), max(1, m(79))

    def position(self) -> tuple[int, int]:
        pt = self.wintypes.POINT()
        self.user32.GetCursorPos(self.ctypes.byref(pt))
        return pt.x, pt.y

    def move_to(self, x: int, y: int) -> None:
        vx, vy, vw, vh = self.desktop()
        x = min(max(x, vx), vx + vw - 1)
        y = min(max(y, vy), vy + vh - 1)
        inp = self.INPUT(type=0)  # INPUT_MOUSE
        inp.u.mi.dx = round((x - vx) * 65535 / max(1, vw - 1))
        inp.u.mi.dy = round((y - vy) * 65535 / max(1, vh - 1))
        inp.u.mi.dwFlags = self.MOVE | self.ABSOLUTE | self.VIRTUALDESK
        self.user32.SendInput(1, self.ctypes.byref(inp), self.ctypes.sizeof(inp))

    def move_by(self, dx: int, dy: int) -> None:
        x, y = self.position()
        self.move_to(x + dx, y + dy)

class Controller:
    """Moves the real cursor. In dry-run mode it only logs what it would do."""

    KEYS = (
        "backspace", "enter", "tab", "esc", "space", "delete",
        "left", "right", "up", "down", "home", "end", "page_up", "page_down",
        "cmd",  # the Windows key (Command on a Mac) on its own: opens Start
    )

    def __init__(self, dry_run: bool = False) -> None:
        self.dry = dry_run
        self._fx = self._fy = 0.0  # sub-pixel remainder of cursor movement
        self._sx = self._sy = 0.0  # remainder of scrolling
        self._z = 0.0  # remainder of zooming
        self.held: set[str] = set()
        # Windows and macOS (pixel scrolling) take fractions of a wheel notch,
        # which makes scrolling smooth; Linux only takes whole steps.
        self._scroll_q = 0.1 if sys.platform in ("win32", "darwin") else 1.0

        if dry_run:
            return
        if sys.platform == "win32":
            # Work in real pixels everywhere (screen capture does), so live-view
            # taps land exactly where you tapped even with display scaling.
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                pass
        try:
            from pynput.keyboard import Controller as Keyboard
            from pynput.keyboard import Key
            from pynput.mouse import Button
            from pynput.mouse import Controller as Mouse
        except Exception as e:  # pynput raises ImportError/others with no display
            sys.exit(f"Couldn't load pynput to control the mouse: {e}")
        self.mouse = Mouse()
        self.keyboard = Keyboard()
        self.win = None
        if sys.platform == "win32":
            try:
                self.win = _WinPointer()
            except Exception:
                log.exception("Falling back to plain pointer moves")
        self.buttons = {"left": Button.left, "right": Button.right, "middle": Button.middle}
        self.keymap = {name: getattr(Key, name) for name in self.KEYS}
        self.Key = Key

    # -- mouse ------------------------------------------------------------- #
    def move(self, dx: float, dy: float) -> None:
        self._fx += dx
        self._fy += dy
        ix, iy = int(self._fx), int(self._fy)
        self._fx -= ix
        self._fy -= iy
        if not (ix or iy):
            return
        if self.dry:
            log.debug("move %+d %+d", ix, iy)
        else:
            self._move_by(ix, iy)

    def screen_size(self) -> tuple[int, int] | None:
        """Size of the main display, in the same units the cursor uses."""
        try:
            if sys.platform == "win32":
                import ctypes
                u = ctypes.windll.user32
                return u.GetSystemMetrics(0), u.GetSystemMetrics(1)
            if sys.platform == "darwin":
                import Quartz
                b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
                return int(b.size.width), int(b.size.height)
            from Xlib import display
            scr = display.Display().screen()
            return scr.width_in_pixels, scr.height_in_pixels
        except Exception:
            return None

    def abs_move(self, fx: float, fy: float) -> None:
        """Move to a spot given as fractions of the main screen (live view taps)."""
        self._fx = self._fy = 0.0
        fx, fy = min(max(fx, 0.0), 1.0), min(max(fy, 0.0), 1.0)
        if self.dry:
            log.debug("abs %.3f %.3f", fx, fy)
            return
        size = self.screen_size()
        if size:
            self._move_to(round(fx * (size[0] - 1)), round(fy * (size[1] - 1)))

    def cursor_fraction(self) -> tuple[float, float] | None:
        """Where the pointer is, as fractions of the main screen (for drawing it in live view)."""
        if self.dry:
            return None
        size = self.screen_size()
        if not size:
            return None
        x, y = self.mouse.position
        if not (0 <= x < size[0] and 0 <= y < size[1]):
            return None  # on another monitor
        return x / size[0], y / size[1]

    def center(self) -> None:
        """Put the pointer in the middle of the main screen (air mode's recenter)."""
        self._fx = self._fy = 0.0
        if self.dry:
            log.info("center")
            return
        size = self.screen_size()
        if size:
            self._move_to(size[0] // 2, size[1] // 2)

    def _move_by(self, dx: int, dy: int) -> None:
        if self.win:
            try:
                return self.win.move_by(dx, dy)
            except Exception:
                self.win = None  # don't keep failing; use pynput from now on
        self.mouse.move(dx, dy)

    def _move_to(self, x: int, y: int) -> None:
        if self.win:
            try:
                return self.win.move_to(x, y)
            except Exception:
                self.win = None
        self.mouse.position = (x, y)

    def click(self, button: str, count: int = 1) -> None:
        if self.dry:
            log.info("click %s x%d", button, count)
        else:
            self.mouse.click(self.buttons[button], count)

    def down(self, button: str) -> None:
        if button in self.held:
            return
        self.held.add(button)
        if self.dry:
            log.info("press %s", button)
        else:
            self.mouse.press(self.buttons[button])

    def up(self, button: str) -> None:
        if button not in self.held:
            return
        self.held.discard(button)
        if self.dry:
            log.info("release %s", button)
        else:
            self.mouse.release(self.buttons[button])

    def scroll(self, dx: float, dy: float) -> None:
        q = self._scroll_q
        self._sx += dx
        self._sy += dy
        ox = int(self._sx / q) * q
        oy = int(self._sy / q) * q
        self._sx -= ox
        self._sy -= oy
        if not (ox or oy):
            return
        if self.dry:
            log.debug("scroll %+.1f %+.1f", ox, oy)
        elif sys.platform == "darwin":
            self._mac_scroll(ox, oy)
        else:
            self.mouse.scroll(ox, oy)

    MAC_NOTCH_PX = 48  # one wheel notch, in pixels (pynput's own Mac scroll is only 10)

    def _mac_scroll(self, dx: float, dy: float) -> None:
        import Quartz
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateScrollWheelEvent(
            None, Quartz.kCGScrollEventUnitPixel, 2,
            int(round(dy * self.MAC_NOTCH_PX)), int(round(dx * self.MAC_NOTCH_PX))))

    def zoom(self, steps: float) -> None:
        """Positive zooms in. Ctrl + wheel on Windows/Linux, Cmd +/- on macOS."""
        self._z += steps
        n = int(self._z)
        self._z -= n
        if not n:
            return
        if self.dry:
            log.info("zoom %+d", n)
            return
        if sys.platform == "darwin":
            key = "=" if n > 0 else "-"
            with self.keyboard.pressed(self.Key.cmd):
                for _ in range(abs(n)):
                    self.keyboard.press(key)
                    self.keyboard.release(key)
        else:
            with self.keyboard.pressed(self.Key.ctrl):
                self.mouse.scroll(0, n)

    # -- keyboard ---------------------------------------------------------- #
    def type_text(self, text: str) -> None:
        if self.dry:
            log.info("type %r", text)
        else:
            self.keyboard.type(text)

    MODS = ("ctrl", "alt", "shift", "cmd")

    def combo(self, mods: list[str], key: str) -> None:
        """A shortcut like ctrl+c. `key` is one character or a name in KEYS."""
        if self.dry:
            log.info("combo %s+%s", "+".join(mods), key)
            return
        k = self.keymap.get(key, key)
        held = [self.Key.cmd if m == "cmd" else getattr(self.Key, m) for m in mods]
        for m in held:
            self.keyboard.press(m)
        try:
            self.keyboard.press(k)
            self.keyboard.release(k)
        finally:
            for m in reversed(held):
                self.keyboard.release(m)

    def key(self, name: str) -> None:
        if self.dry:
            log.info("key %s", name)
        else:
            k = self.keymap[name]
            self.keyboard.press(k)
            self.keyboard.release(k)

    def release_all(self) -> None:
        for b in list(self.held):
            self.up(b)


# --------------------------------------------------------------------------- #
# Message handling
# --------------------------------------------------------------------------- #
def _num(v, limit: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise ValueError("not a number")
    return max(-limit, min(limit, float(v)))


def handle(ctl: Controller, msg: dict) -> None:
    t = msg.get("t")
    if t == "m":
        ctl.move(_num(msg.get("x", 0), MAX_MOVE), _num(msg.get("y", 0), MAX_MOVE))
    elif t == "s":
        ctl.scroll(_num(msg.get("x", 0), MAX_SCROLL), _num(msg.get("y", 0), MAX_SCROLL))
    elif t == "combo":
        mods = msg.get("mods")
        key = msg.get("key")
        if not (isinstance(mods, list) and mods and all(m in Controller.MODS for m in mods)):
            raise ValueError("bad modifiers")
        if not (isinstance(key, str) and (key in Controller.KEYS or len(key) == 1)):
            raise ValueError("bad key")
        ctl.combo(list(dict.fromkeys(mods)), key)
    elif t == "abs":
        ctl.abs_move(_num(msg.get("x", 0), 1.0), _num(msg.get("y", 0), 1.0))
    elif t == "center":
        ctl.center()
    elif t == "z":
        ctl.zoom(_num(msg.get("v", 0), MAX_SCROLL))
    elif t in ("c", "d", "u"):
        b = msg.get("b", "left")
        if b not in ("left", "right", "middle"):
            raise ValueError("bad button")
        if t == "c":
            ctl.click(b, 2 if msg.get("n") == 2 else 1)
        elif t == "d":
            ctl.down(b)
        else:
            ctl.up(b)
    elif t == "txt":
        v = msg.get("v")
        if isinstance(v, str) and v:
            ctl.type_text(v[:MAX_TEXT])
    elif t == "k":
        if msg.get("v") in Controller.KEYS:
            ctl.key(msg["v"])
    elif t == "ping":
        pass
    else:
        raise ValueError("unknown message")


async def index(request: web.Request) -> web.Response:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = html.replace("__HTTPS_PORT__", str(request.app["https_port"] or 0)).replace("__LOCAL__", "1")
    return web.Response(
        text=html, content_type="text/html", headers={"Cache-Control": "no-cache"}
    )


async def ca_cert(request: web.Request) -> web.Response:
    """The phone downloads this once and trusts it (needed for air mouse)."""
    der = request.app["ca_der"]
    if not der:
        raise web.HTTPNotFound()
    return web.Response(body=der, content_type="application/x-x509-ca-cert")


async def ping(request: web.Request) -> web.Response:
    # The HTTP page fetches this over HTTPS to check if the phone trusts us.
    return web.Response(text="ok", headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    app = request.app
    ws = web.WebSocketResponse(heartbeat=15, max_msg_size=8192)
    await ws.prepare(request)
    ip = request.remote or "?"

    # ---- pairing ---------------------------------------------------------- #
    fails = app["fails"]
    now = time.monotonic()
    recent = [t for t in fails.get(ip, []) if now - t < FAIL_WINDOW]
    fails[ip] = recent
    if len(recent) >= MAX_FAILS:
        await ws.send_json({"t": "auth", "ok": False, "why": "locked"})
        await ws.close()
        return ws

    try:
        first = await asyncio.wait_for(ws.receive(), timeout=10)
        data = json.loads(first.data) if first.type == WSMsgType.TEXT else {}
    except (asyncio.TimeoutError, ValueError, TypeError):
        data = {}
    code = str(data.get("code", "")) if data.get("t") == "auth" else ""
    if not hmac.compare_digest(code.encode(), app["code"].encode()):
        recent.append(time.monotonic())
        log.warning("Wrong pairing code from %s", ip)
        await ws.send_json({"t": "auth", "ok": False, "why": "code"})
        await ws.close()
        return ws

    fails.pop(ip, None)
    await ws.send_json({"t": "auth", "ok": True, "host": socket.gethostname(), "os": sys.platform,
                        "live": bool(app["bouse"].screen)})
    log.info("Phone connected: %s", ip)

    # ---- control loop ----------------------------------------------------- #
    ctl: Controller = app["ctl"]
    live_stop: asyncio.Event | None = None
    try:
        async for m in ws:
            if m.type != WSMsgType.TEXT:
                continue
            try:
                msg = json.loads(m.data)
                if msg.get("t") == "ping":  # the phone measuring response time
                    await ws.send_str(json.dumps({"t": "pong", "id": msg.get("id")}))
                    continue
                if msg.get("t") == "where":  # where's the pointer? (live view joystick)
                    await ws.send_str(json.dumps({"t": "cur", "p": ctl.cursor_fraction()}))
                    continue
                if msg.get("t") == "live":  # live view on/off
                    if live_stop:
                        live_stop.set(); live_stop = None
                    screen = app["bouse"].screen
                    if msg.get("on") and screen:
                        import live
                        live_stop = asyncio.Event()
                        asyncio.create_task(live.stream_jpeg(ws, screen, live_stop))
                    continue
                handle(ctl, msg)
            except (ValueError, TypeError, KeyError, AttributeError):
                continue  # ignore malformed messages
            except Exception:
                log.exception("Input failed")
    finally:
        if live_stop:
            live_stop.set()
        ctl.release_all()  # never leave a button stuck down
        log.info("Phone disconnected: %s", ip)
    return ws


async def connect_page(request: web.Request) -> web.Response:
    """A page on the laptop itself showing the QR code to scan (opened from
    the tray menu). It holds the pairing key, so only this computer can see it."""
    if request.remote not in ("127.0.0.1", "::1"):
        raise web.HTTPForbidden()
    b: "Bouse" = request.app["bouse"]
    url = b.cloud_url or b.local_url
    try:
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=2)
        qr = img.to_string(encoding="unicode")
    except Exception:
        qr = ""
    html = (STATIC / "connect.html").read_text(encoding="utf-8")
    for k, v in {
        "__QR__": qr,
        "__URL__": url,
        "__LOCAL__": f"http://{b.ip}:{b.port}",
        "__CODE__": b.code,
        "__CLOUD__": "1" if b.cloud_url else "",
        "__VERSION__": VERSION,
    }.items():
        html = html.replace(k, v)
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})


async def about(request: web.Request) -> web.Response:
    """Which bouse is running (a newer copy checks this before taking over)."""
    if request.remote not in ("127.0.0.1", "::1"):
        raise web.HTTPForbidden()
    return web.json_response({"app": "bouse", "version": VERSION, "exe": sys.executable, "pid": os.getpid()})


async def quit_handler(request: web.Request) -> web.Response:
    """A newer copy of bouse asking this one to step aside."""
    if request.remote not in ("127.0.0.1", "::1"):
        raise web.HTTPForbidden()
    b: "Bouse" = request.app["bouse"]
    asyncio.get_running_loop().call_later(0.2, b.request_quit)
    return web.json_response({"ok": True})


def make_app(b: "Bouse") -> web.Application:
    app = web.Application()
    app["bouse"] = b
    app["code"] = b.code
    app["ctl"] = b.ctl
    app["fails"] = {}
    app["https_port"] = b.https_port
    app["ca_der"] = b.ca_der
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/connect", connect_page)
    app.router.add_get("/about", about)
    app.router.add_post("/quit", quit_handler)
    app.router.add_get("/bouse-ca.cer", ca_cert)
    app.router.add_get("/ping", ping)
    app.router.add_get("/apple-touch-icon.png", lambda r: web.FileResponse(STATIC / "apple-touch-icon.png"))
    app.router.add_get("/icon.svg", lambda r: web.FileResponse(STATIC / "icon.svg"))
    app.router.add_get("/apple-touch-icon-dark.png", lambda r: web.FileResponse(STATIC / "apple-touch-icon-dark.png"))
    app.router.add_get("/icon-dark.svg", lambda r: web.FileResponse(STATIC / "icon-dark.svg"))
    app.router.add_static("/fonts", STATIC / "fonts")
    return app


class Bouse:
    """Everything bouse runs on the laptop. Used by the command line and by
    the tray app."""

    def __init__(self, port: int = 8765, host: str = "0.0.0.0", https: bool = True,
                 cloud: bool = True, site: str | None = None, relay: str | None = None,
                 dry_run: bool = False, new_code: bool = False, code: str | None = None,
                 new_key: bool = False, bridge: str | None = None) -> None:
        self.port, self.host = port, host
        self.code = load_code(new_code, code)
        self.ctl = Controller(dry_run=dry_run)
        self.ips = local_ips()
        self.ip = self.ips[0]
        self.local_url = f"http://{self.ip}:{port}/#code={self.code}"
        self.notes: list[str] = []
        self.on_quit = None  # set by the tray app; called when a newer bouse takes over
        self._stop: asyncio.Event | None = None

        self.https_port = self.ssl_ctx = self.ca_der = None
        if https:
            try:
                import certs
                chain, key, self.ca_der = certs.make_server_cert(CERT_DIR, self.ips)
                self.ssl_ctx = certs.ssl_context(chain, key)
                self.https_port = port + 1
            except ImportError as e:
                self.notes.append(f"Local air mouse is off: run  pip install -r requirements.txt  ({e})")
            except Exception as e:  # never let HTTPS setup stop the touchpad from working
                self.notes.append(f"Local air mouse is off: couldn't set up HTTPS ({e})")

        self.screen = None
        try:
            import importlib.util
            if importlib.util.find_spec("mss") and not dry_run:
                import live
                live.boost_video_bitrate()
                self.screen = live.Screen(self.ctl)
        except Exception as e:
            self.notes.append(f"Live view is off ({e})")

        self.agent = None
        self.cloud_url = None
        if cloud:
            try:
                import importlib.util
                import cloud as cloudmod
                if importlib.util.find_spec("aiortc") is None:
                    raise ImportError("aiortc")
                key = cloudmod.load_or_make_key(KEY_FILE, new=new_key)
                self.agent = cloudmod.CloudAgent(key, handle, self.ctl, relay or cloudmod.DEFAULT_RELAY, screen=self.screen,
                                                 bridge=bridge or cloudmod.DEFAULT_BRIDGE)
                self.cloud_url = cloudmod.pairing_url(site or cloudmod.DEFAULT_SITE, key)
            except ImportError as e:
                self.notes.append(f"Web mode is off: run  pip install -r requirements.txt  to get 'aiortc'. ({e})")

        for n in self.notes:
            log.warning(n)

    def banner(self, dry_run: bool = False) -> None:
        print()
        print("  bouse is running" + ("  (dry run: the mouse won't move)" if dry_run else ""))
        print()
        if self.cloud_url:
            print("  Scan this with your phone's camera. It opens bouse on the web and")
            print("  connects straight to this laptop (air and desk modes work right away):")
            print_qr(self.cloud_url)
            print("  Same Wi-Fi with no internet? Open this instead:")
        else:
            print("  Open this on your phone:")
        print(f"    http://{self.ip}:{self.port}    pairing code {self.code}")
        for other in self.ips[1:]:
            print(f"    http://{other}:{self.port}    (another network)")
        if not self.cloud_url:
            print()
            print("  Or scan this (it pairs automatically):")
            print_qr(self.local_url)
        for n in self.notes:
            print(f"  ({n})")
        print()
        print("  Ctrl+C to stop.")
        print()

    def request_quit(self) -> None:
        if self.on_quit:
            self.on_quit()
        elif self._stop:
            self._stop.set()

    async def run(self, stop: asyncio.Event | None = None) -> None:
        self._stop = stop = stop or asyncio.Event()
        runner = web.AppRunner(make_app(self))
        await runner.setup()
        await web.TCPSite(runner, self.host, self.port).start()
        if self.https_port and self.ssl_ctx:
            await web.TCPSite(runner, self.host, self.https_port, ssl_context=self.ssl_ctx).start()
        agent_task = asyncio.create_task(self.agent.run()) if self.agent else None
        try:
            while not (stop and stop.is_set()):  # wake every second so Ctrl+C works on Windows
                await asyncio.sleep(1)
        finally:
            if agent_task:
                agent_task.cancel()
            self.ctl.release_all()
            await runner.cleanup()


def main() -> None:
    p = argparse.ArgumentParser(description="Use your phone as a mouse for this computer.")
    p.add_argument("--port", type=int, default=8765, help="HTTP port (HTTPS uses the next one)")
    p.add_argument("--no-https", action="store_true", help="no local HTTPS (local air mouse won't work)")
    p.add_argument("--no-cloud", action="store_true", help="don't use the web version (bouse on Vercel)")
    p.add_argument("--site", help="address of the web version")
    p.add_argument("--relay", help="ntfy-style message relay for connecting the web version")
    p.add_argument("--bridge", help="bouse relay (WebSocket) address, e.g. wss://bouse-relay.example.workers.dev")
    p.add_argument("--host", default="0.0.0.0", help="interface to listen on")
    p.add_argument("--new-code", action="store_true", help="make a new local pairing code")
    p.add_argument("--new-key", action="store_true", help="make a new web pairing key (re-scan the QR)")
    p.add_argument("--code", help="use this 4-digit pairing code")
    p.add_argument("--dry-run", action="store_true", help="log input instead of moving the mouse")
    p.add_argument("-v", "--verbose", action="store_true", help="log every movement")
    args = p.parse_args()

    if args.code and not (args.code.isdigit() and len(args.code) == 4):
        p.error("--code must be 4 digits")

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s  %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("aiohttp.access", "aioice", "aiortc"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    b = Bouse(port=args.port, host=args.host, https=not args.no_https, cloud=not args.no_cloud,
              site=args.site, relay=args.relay, dry_run=args.dry_run, new_code=args.new_code,
              code=args.code, new_key=args.new_key, bridge=args.bridge)
    b.banner(args.dry_run)
    try:
        asyncio.run(b.run())
    except KeyboardInterrupt:
        pass
    except OSError as e:
        sys.exit(f"Couldn't start the server: {e}\nIs bouse already running? Try another port with --port.")


if __name__ == "__main__":
    main()
