"""
Cloud mode: the phone opens bouse on Vercel (real HTTPS, so the gyroscope
and accelerometer work with no certificate setup) and connects straight to
this laptop over WebRTC.

To start a WebRTC connection the two sides swap a short "offer" and "answer".
They swap them through ntfy.sh, a free public message relay. Everything sent
through it is compressed and then encrypted (AES-256-GCM) with a key that only
the laptop and the phone know: it's in the QR code you scan. The relay only
ever sees ciphertext under a random-looking topic name.

After that, mouse input flows directly phone -> laptop (peer to peer on your
Wi-Fi), not through any server.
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
    def __init__(self, key: bytes, handle, ctl, relay: str = DEFAULT_RELAY, screen=None) -> None:
        self.screen = screen  # live view (None if screen capture isn't available)
        self.key = key
        self.topic = topic_for(key)
        self.relay = relay.rstrip("/")
        self.handle = handle  # server.handle(ctl, msg)
        self.ctl = ctl
        self.peers: set = set()
        self.seen: set[str] = set()
        self.status = "starting"

    async def run(self) -> None:
        delay = 1.0
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_read=90)) as http:
            self.http = http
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
            if env.get("from") != "phone":
                return
            msg = open_sealed(self.key, env["data"])
        except Exception:
            return  # not ours, or tampered with: ignore silently
        sid = str(msg.get("sid", ""))
        if msg.get("type") != "offer" or not sid or sid in self.seen:
            return
        if abs(time.time() - float(msg.get("ts", 0))) > MAX_AGE:
            return
        self.seen.add(sid)
        asyncio.create_task(self._accept(sid, msg["sdp"]))

    async def _post(self, obj: dict) -> None:
        body = json.dumps({"from": "laptop", "data": seal(self.key, obj)})
        async with self.http.post(f"{self.relay}/{self.topic}", data=body.encode()) as r:
            r.raise_for_status()

    async def _accept(self, sid: str, offer_sdp: str) -> None:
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
            await self._post({"type": "answer", "sid": sid, "sdp": pc.localDescription.sdp, "ts": time.time()})
            await asyncio.sleep(20)
            if not opened and pc in self.peers:  # answered, but nothing got through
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
