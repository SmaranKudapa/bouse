"""
Live view: stream this computer's screen to the phone.

The web version sends it as real video over the same WebRTC connection the
mouse uses (smooth, and only while live view is open). The local version
sends JPEG frames over the WebSocket instead.

The phone sends back where you tapped as a fraction of the screen (0..1),
so taps land in the right place whatever the resolution or scaling.
"""

from __future__ import annotations

import asyncio
import fractions
import io
import logging
import sys
import threading
import time

from PIL import Image, ImageDraw

log = logging.getLogger("bouse.live")

MAX_WIDTH = 1440     # frames are scaled down to this width at most
VIDEO_FPS = 30
JPEG_FPS = 12        # local (WebSocket) mode
JPEG_WIDTH = 1280
JPEG_QUALITY = 70

_tls = threading.local()


def _grabber():
    # mss handles aren't thread-safe; give each worker thread its own
    if not hasattr(_tls, "sct"):
        import mss
        _tls.sct = (getattr(mss, "MSS", None) or mss.mss)()
    return _tls.sct


# A classic arrow pointer, drawn onto frames (screen captures don't include the cursor).
_ARROW = [(0, 0), (0, 21), (5, 16), (9, 25), (13, 23), (9, 15), (16, 15)]


class Screen:
    """Captures the main display, scaled, with the pointer drawn in."""

    def __init__(self, ctl) -> None:
        self.ctl = ctl

    def grab(self, max_width: int = MAX_WIDTH) -> Image.Image:
        if sys.platform == "darwin":  # macOS needs Screen Recording permission to show windows
            import macos
            macos.ask_screen()
        sct = _grabber()
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        w, h = img.size
        if w > max_width:
            h = int(h * max_width / w)
            w = max_width
        w, h = w // 2 * 2, h // 2 * 2  # video needs even sizes
        if (w, h) != img.size:
            img = img.resize((w, h), Image.BILINEAR)
        pos = self.ctl.cursor_fraction()
        if pos:
            s = max(1.0, w / 1280) * 1.25
            x, y = pos[0] * w, pos[1] * h
            pts = [(x + px * s, y + py * s) for px, py in _ARROW]
            d = ImageDraw.Draw(img)
            d.polygon(pts, fill=(255, 255, 255), outline=(0, 0, 0), width=max(1, int(1.6 * s)))
        return img

    def jpeg(self) -> bytes:
        buf = io.BytesIO()
        self.grab(JPEG_WIDTH).save(buf, "JPEG", quality=JPEG_QUALITY)
        return buf.getvalue()


def boost_video_bitrate() -> None:
    """aiortc's defaults (0.5 to 1.5 Mbps) are tuned for webcams and make screen
    text mushy. On a home network we can afford far more."""
    try:
        from aiortc.codecs import h264, vpx
        vpx.DEFAULT_BITRATE, vpx.MAX_BITRATE = 4_000_000, 10_000_000
        h264.DEFAULT_BITRATE, h264.MAX_BITRATE = 4_000_000, 10_000_000
    except Exception:
        pass


def make_track(screen: Screen, wanted: asyncio.Event):
    """A WebRTC video track of the screen. It only produces frames while
    `wanted` is set (live view open on the phone), so it costs nothing otherwise."""
    import av
    from aiortc import MediaStreamTrack

    class ScreenTrack(MediaStreamTrack):
        kind = "video"

        def __init__(self) -> None:
            super().__init__()
            self._t0: float | None = None
            self._last = 0.0

        async def recv(self):
            await wanted.wait()
            now = time.monotonic()
            if self._t0 is None:
                self._t0 = now
            pause = self._last + 1 / VIDEO_FPS - now
            if pause > 0:
                await asyncio.sleep(pause)
            self._last = time.monotonic()
            try:
                img = await asyncio.to_thread(screen.grab)
            except Exception:
                log.exception("Screen capture failed")
                await asyncio.sleep(1)
                img = Image.new("RGB", (640, 360))
            frame = av.VideoFrame.from_image(img)
            frame.pts = int((self._last - self._t0) * 90000)
            frame.time_base = fractions.Fraction(1, 90000)
            return frame

    return ScreenTrack()


async def stream_jpeg(ws, screen: Screen, stop: asyncio.Event) -> None:
    """Local mode: push JPEG frames down the WebSocket until told to stop."""
    while not stop.is_set() and not ws.closed:
        t = time.monotonic()
        try:
            data = await asyncio.to_thread(screen.jpeg)
            await ws.send_bytes(data)
        except Exception:
            log.exception("Live view frame failed")
            return
        await asyncio.sleep(max(0.0, 1 / JPEG_FPS - (time.monotonic() - t)))
