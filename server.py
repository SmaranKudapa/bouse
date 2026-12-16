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
import secrets
import socket
import sys
import time
from pathlib import Path

from aiohttp import WSMsgType, web

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
CODE_FILE = HERE / ".bouse-code"
CERT_DIR = HERE / ".bouse-certs"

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
class Controller:
    """Moves the real cursor. In dry-run mode it only logs what it would do."""

    KEYS = (
        "backspace", "enter", "tab", "esc", "space", "delete",
        "left", "right", "up", "down", "home", "end", "page_up", "page_down",
    )

    def __init__(self, dry_run: bool = False) -> None:
        self.dry = dry_run
        self._fx = self._fy = 0.0  # sub-pixel remainder of cursor movement
        self._sx = self._sy = 0.0  # remainder of scrolling
        self._z = 0.0  # remainder of zooming
        self.held: set[str] = set()
        # Windows accepts fractional wheel notches (smooth scrolling); pynput's
        # macOS and Linux backends only take whole steps.
        self._scroll_q = 0.1 if sys.platform == "win32" else 1.0

        if dry_run:
            return
        try:
            from pynput.keyboard import Controller as Keyboard
            from pynput.keyboard import Key
            from pynput.mouse import Button
            from pynput.mouse import Controller as Mouse
        except Exception as e:  # pynput raises ImportError/others with no display
            sys.exit(f"Couldn't load pynput to control the mouse: {e}")
        self.mouse = Mouse()
        self.keyboard = Keyboard()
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
            self.mouse.move(ix, iy)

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
        else:
            self.mouse.scroll(ox, oy)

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
    html = html.replace("__HTTPS_PORT__", str(request.app["https_port"] or 0))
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
    await ws.send_json({"t": "auth", "ok": True, "host": socket.gethostname()})
    log.info("Phone connected: %s", ip)

    # ---- control loop ----------------------------------------------------- #
    ctl: Controller = app["ctl"]
    try:
        async for m in ws:
            if m.type != WSMsgType.TEXT:
                continue
            try:
                handle(ctl, json.loads(m.data))
            except (ValueError, TypeError, KeyError, AttributeError):
                continue  # ignore malformed messages
            except Exception:
                log.exception("Input failed")
    finally:
        ctl.release_all()  # never leave a button stuck down
        log.info("Phone disconnected: %s", ip)
    return ws


def make_app(code: str, ctl: Controller, https_port: int | None = None,
             ca_der: bytes | None = None) -> web.Application:
    app = web.Application()
    app["code"] = code
    app["ctl"] = ctl
    app["fails"] = {}
    app["https_port"] = https_port
    app["ca_der"] = ca_der
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/bouse-ca.cer", ca_cert)
    app.router.add_get("/ping", ping)
    app.router.add_get("/apple-touch-icon.png", lambda r: web.FileResponse(STATIC / "apple-touch-icon.png"))
    app.router.add_get("/icon.svg", lambda r: web.FileResponse(STATIC / "icon.svg"))
    return app


async def serve(app: web.Application, host: str, port: int, https_port: int | None, ssl_ctx) -> None:
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    if https_port and ssl_ctx:
        await web.TCPSite(runner, host, https_port, ssl_context=ssl_ctx).start()
    try:
        while True:  # wake every second so Ctrl+C works on Windows too
            await asyncio.sleep(1)
    finally:
        await runner.cleanup()


def main() -> None:
    p = argparse.ArgumentParser(description="Use your phone as a trackpad over Wi-Fi.")
    p.add_argument("--port", type=int, default=8765, help="HTTP port (HTTPS uses the next one)")
    p.add_argument("--no-https", action="store_true", help="HTTP only (air mouse won't work)")
    p.add_argument("--host", default="0.0.0.0", help="interface to listen on")
    p.add_argument("--new-code", action="store_true", help="make a new pairing code")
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
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

    code = load_code(args.new_code, args.code)
    ctl = Controller(dry_run=args.dry_run)
    ips = local_ips()
    ip = ips[0]

    https_port = ssl_ctx = ca_der = None
    if not args.no_https:
        try:
            import certs
            chain, key, ca_der = certs.make_server_cert(CERT_DIR, ips)
            ssl_ctx = certs.ssl_context(chain, key)
            https_port = args.port + 1
        except ImportError:
            print("  (Air mouse is off: run  pip install -r requirements.txt  to get 'cryptography'.)")
        except Exception as e:  # never let HTTPS setup stop the touchpad from working
            print(f"  (Air mouse is off: couldn't set up HTTPS: {e})")

    url = f"http://{ip}:{args.port}/#code={code}"

    print()
    print("  bouse is running" + ("  (dry run: the mouse won't move)" if args.dry_run else ""))
    print()
    print(f"  Open this on your phone:  http://{ip}:{args.port}")
    for other in ips[1:]:
        print(f"  or, on another network:   http://{other}:{args.port}")
    print(f"  Pairing code:             {code}")
    if https_port:
        print(f"  Air mouse (secure):       https://{ip}:{https_port}")
        print("                            needs a one-time certificate install, see README")
    print()
    print("  Or scan this with your phone's camera (it pairs automatically):")
    print_qr(url)
    print("  Ctrl+C to stop.")
    print()

    app = make_app(code, ctl, https_port, ca_der)
    try:
        asyncio.run(serve(app, args.host, args.port, https_port, ssl_ctx))
    except KeyboardInterrupt:
        pass
    except OSError as e:
        sys.exit(f"Couldn't start the server: {e}\nIs bouse already running? Try another port with --port.")


if __name__ == "__main__":
    main()
