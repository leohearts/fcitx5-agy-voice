#!/usr/bin/env python3
"""macOS platform adapter using pure ctypes (AXUIElement caret/context + CGEvent text/hotkey)."""

import ctypes
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

if sys.platform == "darwin":
    _cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    _cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    _as = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
else:
    _cf = _cg = _as = None

kCFStringEncodingUTF8 = 0x08000100
kAXValueTypeCGPoint = 1
kAXValueTypeCGSize = 2
kAXValueTypeCGRect = 3

kCGHIDEventTap = 0
kCGSessionEventTap = 1
kCGHeadInsertEventTap = 0
kCGEventTapOptionDefault = 0
kCGEventKeyDown = 10
kCGKeyboardEventKeycode = 9

kCGEventFlagMaskControl = 1 << 18
kCGEventFlagMaskAlternate = 1 << 19
kCGEventFlagMaskCommand = 1 << 20
kCGEventFlagMaskShift = 1 << 17

# macOS virtual keycodes
KEYCODE_M = 46
KEYCODE_SPACE = 49
KEYCODE_RETURN = 36
KEYCODE_ESCAPE = 53


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


def _cfstr(s: str):
    _cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    _cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    return _cf.CFStringCreateWithCString(None, s.encode("utf-8"), kCFStringEncodingUTF8)


def _cf_to_str(ref) -> str:
    if not ref or not _cf:
        return ""
    _cf.CFStringGetLength.argtypes = [ctypes.c_void_p]
    _cf.CFStringGetLength.restype = ctypes.c_long
    _cf.CFStringGetCString.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_long,
        ctypes.c_uint32,
    ]
    _cf.CFStringGetCString.restype = ctypes.c_bool
    n = _cf.CFStringGetLength(ref)
    if n <= 0:
        return ""
    buf = ctypes.create_string_buffer(n * 4 + 1)
    if _cf.CFStringGetCString(ref, buf, len(buf), kCFStringEncodingUTF8):
        return buf.value.decode("utf-8", errors="replace")
    return ""


def _cf_release(ref) -> None:
    if ref and _cf:
        _cf.CFRelease.argtypes = [ctypes.c_void_p]
        _cf.CFRelease(ref)


def check_accessibility_trusted() -> bool:
    if not _as:
        return False
    _as.AXIsProcessTrusted.restype = ctypes.c_bool
    return bool(_as.AXIsProcessTrusted())


def _ax_copy_attr(elem, attr_name: str):
    if not _as or not elem:
        return None
    _as.AXUIElementCopyAttributeValue.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _as.AXUIElementCopyAttributeValue.restype = ctypes.c_int32
    key = _cfstr(attr_name)
    out = ctypes.c_void_p()
    err = _as.AXUIElementCopyAttributeValue(elem, key, ctypes.byref(out))
    _cf_release(key)
    return out.value if err == 0 else None


def _ax_copy_param_attr(elem, attr_name: str, param):
    if not _as or not elem or not param:
        return None
    _as.AXUIElementCopyParameterizedAttributeValue.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _as.AXUIElementCopyParameterizedAttributeValue.restype = ctypes.c_int32
    key = _cfstr(attr_name)
    out = ctypes.c_void_p()
    err = _as.AXUIElementCopyParameterizedAttributeValue(elem, key, param, ctypes.byref(out))
    _cf_release(key)
    return out.value if err == 0 else None


def get_caret_rect() -> tuple[int, int, int, int] | None:
    """Return focused text caret screen rect (x, y, w, h) via macOS AXUIElement."""
    if not _as or not check_accessibility_trusted():
        return None
    _as.AXUIElementCreateSystemWide.restype = ctypes.c_void_p
    _as.AXValueGetValue.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_void_p]
    _as.AXValueGetValue.restype = ctypes.c_bool

    sys_wide = _as.AXUIElementCreateSystemWide()
    if not sys_wide:
        return None
    focused = None
    sel_range = None
    bounds_val = None
    try:
        focused = _ax_copy_attr(sys_wide, "AXFocusedUIElement")
        if not focused:
            return None
        sel_range = _ax_copy_attr(focused, "AXSelectedTextRange")
        if sel_range:
            bounds_val = _ax_copy_param_attr(focused, "AXBoundsForRange", sel_range)
            if bounds_val:
                rect = CGRect()
                if _as.AXValueGetValue(bounds_val, kAXValueTypeCGRect, ctypes.byref(rect)):
                    return (
                        int(rect.origin.x),
                        int(rect.origin.y),
                        max(2, int(rect.size.width)),
                        max(16, int(rect.size.height)),
                    )
        pos_val = _ax_copy_attr(focused, "AXPosition")
        size_val = _ax_copy_attr(focused, "AXSize")
        if pos_val:
            pt = CGPoint()
            sz = CGSize(2, 20)
            ok_p = _as.AXValueGetValue(pos_val, kAXValueTypeCGPoint, ctypes.byref(pt))
            if size_val:
                _as.AXValueGetValue(size_val, kAXValueTypeCGSize, ctypes.byref(sz))
                _cf_release(size_val)
            _cf_release(pos_val)
            if ok_p:
                return (int(pt.x), int(pt.y), max(2, int(sz.width)), max(16, int(sz.height)))
    finally:
        _cf_release(bounds_val)
        _cf_release(sel_range)
        _cf_release(focused)
        _cf_release(sys_wide)
    return None


def collect_active_window_context(max_chars: int = 800) -> dict:
    """Collect active macOS app title, window title, and focused text value via AXUIElement."""
    t0 = time.monotonic()
    info = {
        "a11y_is_enabled": str(check_accessibility_trusted()),
        "apps_seen": [],
        "active_app": "",
        "active_window": "",
        "nodes_visited": 0,
        "text": "",
        "elapsed_ms": 0.0,
        "error": "",
    }
    if not _as or not check_accessibility_trusted():
        info["error"] = "Accessibility permission not granted" if _as else "not on macOS"
        return info

    _as.AXUIElementCreateSystemWide.restype = ctypes.c_void_p
    sys_wide = _as.AXUIElementCreateSystemWide()
    app = win = focused = None
    try:
        app = _ax_copy_attr(sys_wide, "AXFocusedApplication")
        snippets: list[str] = []
        if app:
            info["nodes_visited"] += 1
            app_title_ref = _ax_copy_attr(app, "AXTitle")
            app_name = _cf_to_str(app_title_ref)
            _cf_release(app_title_ref)
            info["active_app"] = app_name

            win = _ax_copy_attr(app, "AXFocusedWindow")
            win_title = ""
            if win:
                info["nodes_visited"] += 1
                wt_ref = _ax_copy_attr(win, "AXTitle")
                win_title = _cf_to_str(wt_ref)
                _cf_release(wt_ref)
                info["active_window"] = win_title

            if app_name and win_title:
                snippets.append(f"[{app_name}] {win_title}")
            elif win_title:
                snippets.append(win_title)

        focused = _ax_copy_attr(sys_wide, "AXFocusedUIElement")
        if focused:
            info["nodes_visited"] += 1
            val_ref = _ax_copy_attr(focused, "AXValue")
            val_txt = _cf_to_str(val_ref).strip()
            _cf_release(val_ref)
            if val_txt:
                snippets.append(f"[input] {val_txt[-450:]}")

        info["text"] = "\n".join(snippets)[:max_chars]
    except Exception as e:
        info["error"] = str(e)
    finally:
        _cf_release(focused)
        _cf_release(win)
        _cf_release(app)
        _cf_release(sys_wide)
    info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
    return info


def commit_text(text: str) -> bool:
    """Inject Unicode text directly via CoreGraphics CGEventKeyboardSetUnicodeString."""
    if not _cg or not text:
        return False
    try:
        _cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        _cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        _cg.CGEventKeyboardSetUnicodeString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_uint16),
        ]
        _cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]

        utf16 = text.encode("utf-16-le")
        units = [int.from_bytes(utf16[i : i + 2], "little") for i in range(0, len(utf16), 2)]
        # macOS limits CGEventKeyboardSetUnicodeString to ~20 UTF-16 code units per event.
        for offset in range(0, len(units), 16):
            chunk = units[offset : offset + 16]
            arr = (ctypes.c_uint16 * len(chunk))(*chunk)
            ev_down = _cg.CGEventCreateKeyboardEvent(None, 0, True)
            _cg.CGEventKeyboardSetUnicodeString(ev_down, len(chunk), arr)
            _cg.CGEventPost(kCGHIDEventTap, ev_down)
            _cf_release(ev_down)

            ev_up = _cg.CGEventCreateKeyboardEvent(None, 0, False)
            _cg.CGEventKeyboardSetUnicodeString(ev_up, len(chunk), arr)
            _cg.CGEventPost(kCGHIDEventTap, ev_up)
            _cf_release(ev_up)
        return True
    except Exception:
        return False


def open_path(path: Path) -> None:
    subprocess.Popen(["open", str(path)])


class MacHotkeyListener:
    """Global macOS CGEventTap hotkey + active-recording Space/Return/Esc interceptor."""

    def __init__(
        self,
        hotkey: str,
        on_toggle: Callable[[], None],
        on_finish: Callable[[], None],
        on_cancel: Callable[[], None],
        is_recording: Callable[[], bool],
    ) -> None:
        self._hotkey = hotkey
        self._on_toggle = on_toggle
        self._on_finish = on_finish
        self._on_cancel = on_cancel
        self._is_recording = is_recording
        self._runloop = None
        self._cb_ref = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        if _cg and _cf and check_accessibility_trusted():
            self._thread.start()

    def stop(self) -> None:
        if _cf and self._runloop:
            try:
                _cf.CFRunLoopStop.argtypes = [ctypes.c_void_p]
                _cf.CFRunLoopStop(self._runloop)
            except Exception:
                pass

    def _run(self) -> None:
        if not _cg or not _cf:
            return
        CBTYPE = ctypes.CFUNCTYPE(
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        _cg.CGEventGetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        _cg.CGEventGetIntegerValueField.restype = ctypes.c_int64
        _cg.CGEventGetFlags.argtypes = [ctypes.c_void_p]
        _cg.CGEventGetFlags.restype = ctypes.c_uint64

        want_ctrl = "control" in self._hotkey.lower() or "ctrl" in self._hotkey.lower()
        want_alt = "alt" in self._hotkey.lower() or "option" in self._hotkey.lower()
        want_cmd = "cmd" in self._hotkey.lower() or "meta" in self._hotkey.lower()

        def _cb(_proxy, ev_type, event, _refcon):
            if ev_type == kCGEventKeyDown:
                kc = _cg.CGEventGetIntegerValueField(event, kCGKeyboardEventKeycode)
                flags = _cg.CGEventGetFlags(event)
                has_ctrl = bool(flags & kCGEventFlagMaskControl)
                has_alt = bool(flags & kCGEventFlagMaskAlternate)
                has_cmd = bool(flags & kCGEventFlagMaskCommand)
                if kc == KEYCODE_M and has_ctrl == want_ctrl and has_alt == want_alt and has_cmd == want_cmd:
                    threading.Thread(target=self._on_toggle, daemon=True).start()
                    return None
                if self._is_recording():
                    if kc in (KEYCODE_SPACE, KEYCODE_RETURN):
                        threading.Thread(target=self._on_finish, daemon=True).start()
                        return None
                    if kc == KEYCODE_ESCAPE:
                        threading.Thread(target=self._on_cancel, daemon=True).start()
                        return None
            return event

        self._cb_ref = CBTYPE(_cb)
        _cg.CGEventTapCreate.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint64,
            CBTYPE,
            ctypes.c_void_p,
        ]
        _cg.CGEventTapCreate.restype = ctypes.c_void_p
        tap = _cg.CGEventTapCreate(
            kCGSessionEventTap,
            kCGHeadInsertEventTap,
            kCGEventTapOptionDefault,
            1 << kCGEventKeyDown,
            self._cb_ref,
            None,
        )
        if not tap:
            return
        _cf.CFMachPortCreateRunLoopSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long]
        _cf.CFMachPortCreateRunLoopSource.restype = ctypes.c_void_p
        src = _cf.CFMachPortCreateRunLoopSource(None, tap, 0)
        _cf.CFRunLoopGetCurrent.restype = ctypes.c_void_p
        self._runloop = _cf.CFRunLoopGetCurrent()
        kCFRunLoopCommonModes = ctypes.c_void_p.in_dll(_cf, "kCFRunLoopCommonModes")
        _cf.CFRunLoopAddSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        _cf.CFRunLoopAddSource(self._runloop, src, kCFRunLoopCommonModes)
        _cg.CGEventTapEnable.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        _cg.CGEventTapEnable(tap, True)
        _cf.CFRunLoopRun()
        _cf_release(src)
        _cf_release(tap)
