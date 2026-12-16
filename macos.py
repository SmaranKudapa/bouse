"""
Mac-only helpers for the menu-bar app: the two privacy permissions bouse
needs, a crisp menu-bar icon, and running UI code on the main thread.

macOS makes the user switch these on in System Settings > Privacy & Security:
  - Accessibility: lets bouse move the pointer, click and type. Without it
    macOS silently ignores everything bouse sends.
  - Screen Recording: lets Live view see your windows. Without it the
    picture shows only the wallpaper.
"""

from __future__ import annotations

import logging
import subprocess
import sys

ACCESSIBILITY_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
SCREEN_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"

_asked_screen = False


def can_control(prompt: bool = False) -> bool:
    """True if bouse may move the pointer and type. prompt=True shows macOS's own 'allow' dialog."""
    if sys.platform != "darwin":
        return True
    try:
        import HIServices
        if prompt:
            return bool(HIServices.AXIsProcessTrustedWithOptions({HIServices.kAXTrustedCheckOptionPrompt: True}))
        return bool(HIServices.AXIsProcessTrusted())
    except Exception:
        try:
            import ctypes
            lib = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            lib.AXIsProcessTrusted.restype = ctypes.c_bool
            return bool(lib.AXIsProcessTrusted())
        except Exception:
            return True  # can't tell: don't nag


def can_see_screen() -> bool:
    if sys.platform != "darwin":
        return True
    try:
        import Quartz
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return True


def ask_screen(force: bool = False) -> None:
    """Show macOS's Screen Recording prompt (it only appears once per app; later we open Settings)."""
    global _asked_screen
    if sys.platform != "darwin" or can_see_screen() or (_asked_screen and not force):
        return
    _asked_screen = True
    try:
        import Quartz
        Quartz.CGRequestScreenCaptureAccess()
    except Exception:
        logging.exception("Couldn't ask for Screen Recording")


def open_settings(pane: str) -> None:
    subprocess.Popen(["open", pane])


def on_main(fn) -> None:
    """Run fn on the main thread (AppKit only allows UI changes there)."""
    if sys.platform != "darwin":
        fn()
        return
    try:
        from PyObjCTools import AppHelper
        AppHelper.callAfter(fn)
    except Exception:
        fn()


def use_template_icon(icon, png_path) -> None:
    """Make pystray show a sharp black-and-clear icon that macOS tints for light/dark menu bars."""
    def assert_image() -> None:
        if icon._icon_image is not None:
            return
        import AppKit
        img = AppKit.NSImage.alloc().initWithContentsOfFile_(str(png_path))
        img.setSize_((18, 18))  # points; the file is 2x for Retina
        img.setTemplate_(True)
        icon._icon_image = img
        icon._status_item.button().setImage_(img)
    icon._assert_image = assert_image
