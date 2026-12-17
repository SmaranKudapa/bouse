"""
Cloud mode: the phone opens bouse on Vercel (real HTTPS, so the gyroscope
and accelerometer work with no certificate setup) and connects straight to
this laptop over WebRTC.

To start a WebRTC connection the two sides swap a short "offer" and "answer".
They swap them through bouse's own relay (a small Cloudflare Worker, see
relay/), with ntfy.sh as a backup if that relay is down. Everything sent through either
is compressed and then encrypted (AES-256-GCM) with a key that only the
laptop and the phone know: it's in the QR code you scan. The relays only ever
see ciphertext under a random-looking room name.

After that, mouse input flows directly phone -> laptop (peer to peer),
not through any server. If the network blocks that (campus Wi-Fi, phone
data), the phone sends its (still encrypted) input through bouse's relay
instead: a little slower, but it works anywhere.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import socket
import sys
import time
import zlib
from pathlib import Path

import aiohttp
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = logging.getLogger("bouse.cloud")

DEFAULT_RELAY = "https://ntfy.sh"
DEFAULT_BRIDGE = "wss://bouse-relay.bouse.workers.dev"  # bouse's own relay (relay/worker.js)
DEFAULT_SITE = "https://bouse-sigma.vercel.app"
STUN = "stun:stun.l.google.com:19302"
MAX_AGE = 120  # seconds: ignore offers older than this (replays)


# --------------------------------------------------------------------------- #
# Key, topic and envelope format (mirrored in static/index.html)
# --------------------------------------------------------------------------- #
def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def load_or_make_key(path: Path, new: bool = False) -> bytes:
    if not new and path.exists():
        try:
            key = unb64u(path.read_text().strip())
            if len(key) == 32:
                return key
        except ValueError:
            pass
    key = secrets.token_bytes(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(b64u(key))
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return key


def topic_for(key: bytes) -> str:
    return "bouse-" + hashlib.sha256(b"bouse-topic:" + key).hexdigest()[:32]


def seal(key: bytes, obj: dict) -> str:
    raw = json.dumps(obj, separators=(",", ":")).encode()
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = c.compress(raw) + c.flush()
    iv = os.urandom(12)
    return b64u(iv + AESGCM(key).encrypt(iv, packed, None))


def open_sealed(key: bytes, text: str) -> dict:
    blob = unb64u(text)
    packed = AESGCM(key).decrypt(blob[:12], blob[12:], None)
    return json.loads(zlib.decompress(packed, -15))


def pairing_url(site: str, key: bytes) -> str:
    return f"{site.rstrip('/')}/#k={b64u(key)}"


# --------------------------------------------------------------------------- #
# The agent
# --------------------------------------------------------------------------- #
class CloudAgent:
    def __init__(self, key: bytes, handle, ctl, relay: str = DEFAULT_RELAY, screen=None,
                 bridge: str | None = DEFAULT_BRIDGE) -> None:
        self.screen = screen  # live view (None if screen capture isn't available)
        self.key = key
        self.topic = topic_for(key)
        self.relay = relay.rstrip("/")
        self.handle = handle  # server.handle(ctl, msg)
        self.ctl = ctl
        self.peers: set = set()
        self.seen: set[str] = set()
        self.status = "starting"
        self.bridge = (bridge or "").rstrip("/")
        if "SUBDOMAIN" in self.bridge:
            self.bridge = ""  # not deployed yet
        self.ws = None  # the bridge socket, while connected
        self.pipes: dict[str, dict] = {}  # sid -> {"n": last input number} for phones going through the relay

    async def run(self) -> None:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_read=90)) as http:
            self.http = http
            jobs = [self._ntfy_loop()]
            if self.bridge:
                jobs.append(self._bridge_loop())
            await asyncio.gather(*jobs)

    # ---- bouse's own relay -------------------------------------------- #
    async def _bridge_loop(self) -> None:
        delay, said = 1.0, False
        url = f"{self.bridge}/r/{self.topic}?role=laptop"
        while True:
            try:
                async with self.http.ws_connect(url, heartbeat=30, timeout=aiohttp.ClientWSTimeout(ws_close=5)) as ws:
                    self.ws = ws
                    delay = 1.0
                    if not said:
                        log.info("Connected to the bouse relay")
                        said = True
                    async for m in ws:
                        if m.type != aiohttp.WSMsgType.TEXT:
                            continue
                        try:
                            env = json.loads(m.data)
                        except ValueError:
                            continue
                        if env.get("relay") == "peers":
                            if not env.get("phones"):
                                self._end_pipes()
                            continue
                        await self._on_envelope(env, self._bridge_send)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if said:
                    log.warning("Lost the bouse relay (%s). Retrying", e.__class__.__name__)
                said = False
            self.ws = None
            self._end_pipes()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def _bridge_send(self, obj: dict) -> None:
        if self.ws is None or self.ws.closed:
            raise ConnectionError("not connected to the bouse relay")
        await self.ws.send_str(json.dumps({"from": "laptop", "data": seal(self.key, obj)}))

    def _end_pipes(self) -> None:
        if self.pipes:
            log.info("Phone disconnected (relay)")
            self.pipes.clear()
            self.ctl.release_all()

    # ---- ntfy.sh -------------------------------------------------------- #
    async def _ntfy_loop(self) -> None:
        delay = 1.0
        http = self.http
        while True:
            try:
                async with http.get(f"{self.relay}/{self.topic}/json") as r:
                    r.raise_for_status()
                    self.status = "ready"
                    log.info("Cloud mode ready (waiting for your phone)")
                    delay = 1.0
                    async for line in r.content:
                        if line.strip():
                            self._on_relay_line(line)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.status = "offline"
                log.warning("Can't reach the relay (%s%s). Retrying in %.0fs", e.__class__.__name__,
                            f" {e.status}" if getattr(e, "status", None) else "", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    def _on_relay_line(self, line: bytes) -> None:
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if ev.get("event") != "message":
            return
        try:
            env = json.loads(ev.get("message", ""))
        except ValueError:
            return
        asyncio.create_task(self._on_envelope(env, self._post))

    async def _on_envelope(self, env: dict, reply) -> None:
        """A sealed message from the phone, through either relay. reply(obj) answers the same way."""
        if not isinstance(env, dict) or env.get("from") != "phone":
            return
        try:
            msg = open_sealed(self.key, env["data"])
        except Exception:
            return  # not ours, or tampered with: ignore silently
        kind, sid = msg.get("type"), str(msg.get("sid", ""))
        if not sid:
            return
        if kind == "in":  # input through the relay
            pipe = self.pipes.get(sid)
            n = msg.get("n")
            if pipe is None or not isinstance(n, int) or n <= pipe["n"]:
                return  # unknown session, or a replayed / out-of-date message
            pipe["n"] = n
            m = msg.get("m")
            if not isinstance(m, dict):
                return
            if m.get("t") == "ping":
                await self._pipe_out(sid, {"t": "pong", "id": m.get("id")}, reply)
            elif m.get("t") == "bye":
                self.pipes.pop(sid, None)
                self.ctl.release_all()
                log.info("Phone disconnected (relay)")
            elif m.get("t") != "live":  # no live view through the relay
                try:
                    self.handle(self.ctl, m)
                except (ValueError, TypeError, KeyError, AttributeError):
                    pass
                except Exception:
                    log.exception("Input failed")
            return
        if kind not in ("offer", "pipe") or sid in self.seen:
            return
        if abs(time.time() - float(msg.get("ts", 0))) > MAX_AGE:
            return
        self.seen.add(sid)
        if kind == "offer":
            asyncio.create_task(self._accept(sid, msg["sdp"], reply))
        else:  # the direct connection was blocked: carry input through the relay
            self.pipes = {sid: {"n": 0}}  # one phone at a time
            log.info("Phone connected (through the bouse relay: this network blocks a direct connection)")
            await self._pipe_out(sid, {"t": "auth", "ok": True, "host": socket.gethostname(), "os": sys.platform,
                                       "live": False, "via": "relay"}, reply)

    async def _pipe_out(self, sid: str, m: dict, reply) -> None:
        try:
            await reply({"type": "out", "sid": sid, "m": m})
        except Exception:
            pass

    async def _post(self, obj: dict) -> None:
        body = json.dumps({"from": "laptop", "data": seal(self.key, obj)})
        async with self.http.post(f"{self.relay}/{self.topic}", data=body.encode()) as r:
            r.raise_for_status()

    async def _accept(self, sid: str, offer_sdp: str, reply=None) -> None:
        reply = reply or self._post
        # Imported here so the local (WebSocket) mode still works if aiortc is missing.
        from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription

        pc = RTCPeerConnection(RTCConfiguration(iceServers=[RTCIceServer(urls=STUN)]))
        self.peers.add(pc)
        opened = False
        log.info("Phone is connecting…")
        live_wanted = asyncio.Event()  # set while the phone has live view open

        # Two channels from the phone: "bouse" (reliable: clicks, keys) and
        # "fast" (unordered, never resent: pointer movement, where a late
        # update is worse than a missing one).
        @pc.on("datachannel")
        def on_channel(channel) -> None:
            nonlocal opened
            if channel.label == "bouse":
                opened = True
                log.info("Phone connected (cloud)")
                channel.send(json.dumps({"t": "auth", "ok": True, "host": socket.gethostname(), "os": sys.platform,
                                         "live": bool(self.screen and "m=video" in offer_sdp)}))

            @channel.on("message")
            def on_message(data) -> None:
                if not isinstance(data, str):
                    return
                try:
                    msg = json.loads(data)
                    if msg.get("t") == "ping":  # the phone measuring response time
                        channel.send(json.dumps({"t": "pong", "id": msg.get("id")}))
                        return
                    if msg.get("t") == "where":  # where's the pointer? (live view joystick)
                        channel.send(json.dumps({"t": "cur", "p": self.ctl.cursor_fraction()}))
                        return
                    if msg.get("t") == "live":  # live view on/off
                        live_wanted.set() if msg.get("on") else live_wanted.clear()
                        return
                    self.handle(self.ctl, msg)
                except (ValueError, TypeError, KeyError, AttributeError):
                    pass
                except Exception:
                    log.exception("Input failed")

            @channel.on("close")
            def on_close() -> None:
                if channel.label == "bouse":
                    live_wanted.clear()
                    self.ctl.release_all()

        @pc.on("connectionstatechange")
        async def on_state() -> None:
            if pc.connectionState in ("failed", "closed"):
                if pc in self.peers and not opened:
                    log.info("Phone couldn't connect: this network blocks a direct connection "
                             "(same Wi-Fi or a phone hotspot fixes it)")
                elif pc in self.peers:
                    log.info("Phone disconnected (cloud)")
                self.peers.discard(pc)
                self.ctl.release_all()
                await pc.close()

        try:
            await pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type="offer"))
            if self.screen and "m=video" in offer_sdp:
                import live
                pc.addTrack(live.make_track(self.screen, live_wanted))
            await pc.setLocalDescription(await pc.createAnswer())  # gathers all candidates
            await reply({"type": "answer", "sid": sid, "sdp": pc.localDescription.sdp, "ts": time.time()})
            await asyncio.sleep(20)
            if not opened and pc in self.peers:  # answered, but nothing got through
                if not self.pipes:
                    log.info("Phone couldn't connect: this network blocks a direct connection "
                             "(same Wi-Fi or a phone hotspot fixes it)")
                self.peers.discard(pc)
                await pc.close()
        except Exception as e:
            if getattr(e, "status", None) in (429, 403):
                log.warning("The relay (ntfy.sh) refused: this network has used up its free messages for today. "
                            "A phone hotspot works around it.")
            else:
                log.exception("Couldn't answer the phone")
            self.peers.discard(pc)
            await pc.close()
