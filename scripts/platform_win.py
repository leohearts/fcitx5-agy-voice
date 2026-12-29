#!/usr/bin/env python3
"""Windows platform adapter using pure stdlib ctypes (Win32 hotkeys, caret, context, SendInput)."""

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

if sys.platform == "win32":
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
else:
    user32 = None
    kernel32 = None

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104

WH_KEYBOARD_LL = 13
VK_SPACE = 0x20
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

INPUT_KEYBOARD = 1
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_KEYUP = 0x0002


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("flags", wt.DWORD),
        ("hwndActive", wt.HWND),
        ("hwndFocus", wt.HWND),
        ("hwndCapture", wt.HWND),
        ("hwndMenuOwner", wt.HWND),
        ("hwndMoveSize", wt.HWND),
        ("hwndCaret", wt.HWND),
        ("rcCaret", wt.RECT),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


def apply_no_activate(hwnd: int, click_through: bool = False) -> None:
    if not user32 or not hwnd:
        return
    try:
        get_ptr = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_ptr = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get_ptr.argtypes = [wt.HWND, ctypes.c_int]
        get_ptr.restype = ctypes.c_ssize_t
        set_ptr.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_ptr.restype = ctypes.c_ssize_t

        style = get_ptr(hwnd, GWL_EXSTYLE)
        style |= WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
        if click_through:
            style |= WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        set_ptr(hwnd, GWL_EXSTYLE, style)
    except Exception:
        pass


def get_caret_rect() -> tuple[int, int, int, int] | None:
    """Return focused text caret screen rect (x, y, w, h) via GetGUIThreadInfo."""
    if not user32:
        return None
    try:
        fg = user32.GetForegroundWindow()
        if not fg:
            return None
        tid = user32.GetWindowThreadProcessId(fg, None)
        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(GUITHREADINFO)
        if not user32.GetGUIThreadInfo(tid, ctypes.byref(gti)):
            return None
        if gti.hwndCaret:
            pt1 = wt.POINT(gti.rcCaret.left, gti.rcCaret.top)
            pt2 = wt.POINT(gti.rcCaret.right, gti.rcCaret.bottom)
            if user32.ClientToScreen(gti.hwndCaret, ctypes.byref(pt1)) and user32.ClientToScreen(
                gti.hwndCaret, ctypes.byref(pt2)
            ):
                w = max(2, pt2.x - pt1.x)
                h = max(16, pt2.y - pt1.y)
                return (pt1.x, pt1.y, w, h)
        # Fallback: bottom-left area of focused control or foreground window
        target = gti.hwndFocus or fg
        rc = wt.RECT()
        if user32.GetWindowRect(target, ctypes.byref(rc)):
            return (rc.left + 24, rc.top + 36, 2, 20)
    except Exception:
        pass
    return None


def _get_window_text(hwnd: int, max_chars: int = 512) -> str:
    if not user32 or not hwnd:
        return ""
    try:
        length = user32.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, 0)
        if length <= 0:
            length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        n = min(int(length) + 1, max_chars + 1)
        buf = ctypes.create_unicode_buffer(n)
        copied = user32.SendMessageW(hwnd, WM_GETTEXT, n, buf)
        if copied <= 0:
            user32.GetWindowTextW(hwnd, buf, n)
        return buf.value
    except Exception:
        return ""


def _get_process_name(pid: int) -> str:
    if not kernel32 or pid <= 0:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wt.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).stem
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(handle)
    return ""


def collect_active_window_context(max_chars: int = 800) -> dict:
    """Collect active Windows app title and focused edit control text."""
    t0 = time.monotonic()
    info = {
        "a11y_is_enabled": "win32",
        "apps_seen": [],
        "active_app": "",
        "active_window": "",
        "nodes_visited": 0,
        "text": "",
        "elapsed_ms": 0.0,
        "error": "",
    }
    if not user32:
        info["error"] = "not on Windows"
        return info
    try:
        fg = user32.GetForegroundWindow()
        if not fg:
            return info
        pid = wt.DWORD(0)
        tid = user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        app_name = _get_process_name(pid.value)
        title = _get_window_text(fg, 256).strip()
        info["active_app"] = app_name
        info["active_window"] = title
        snippets: list[str] = []
        if app_name and title:
            snippets.append(f"[{app_name}] {title}")
        elif title:
            snippets.append(title)

        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(GUITHREADINFO)
        if user32.GetGUIThreadInfo(tid, ctypes.byref(gti)) and gti.hwndFocus:
            info["nodes_visited"] += 1
            ctrl_txt = _get_window_text(gti.hwndFocus, max_chars).strip()
            if ctrl_txt and ctrl_txt != title:
                snippets.append(f"[input] {ctrl_txt[-400:]}")
        info["text"] = "\n".join(snippets)[:max_chars]
    except Exception as e:
        info["error"] = str(e)
    info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
    return info


def commit_text(text: str) -> bool:
    """Inject arbitrary Unicode text (including CJK and Emoji) directly via Win32 SendInput."""
    if not user32 or not text:
        return False
    try:
        utf16 = text.encode("utf-16-le")
        units = [
            int.from_bytes(utf16[i : i + 2], "little") for i in range(0, len(utf16), 2)
        ]
        events = (INPUT * (len(units) * 2))()
        idx = 0
        for code in units:
            events[idx].type = INPUT_KEYBOARD
            events[idx].union.ki = KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0)
            idx += 1
            events[idx].type = INPUT_KEYBOARD
            events[idx].union.ki = KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
            idx += 1
        sent = user32.SendInput(len(events), events, ctypes.sizeof(INPUT))
        return sent == len(events)
    except Exception:
        return False


def open_path(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])


def parse_hotkey(hotkey_str: str) -> tuple[int, int]:
    mods = 0
    vk = ord("M")
    for part in hotkey_str.replace("-", "+").split("+"):
        p = part.strip().lower()
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p in ("alt", "option"):
            mods |= MOD_ALT
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p in ("win", "super", "meta", "cmd"):
            mods |= MOD_WIN
        elif len(p) == 1 and p.isalnum():
            vk = ord(p.upper())
        elif p.startswith("f") and p[1:].isdigit():
            vk = 0x70 + int(p[1:]) - 1
    return (mods or (MOD_CONTROL | MOD_ALT)) | MOD_NOREPEAT, vk


class WinHotkeyListener:
    """Global Win32 hotkey + active-recording Space/Enter/Esc interceptor."""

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
        self._tid = 0
        self._stop = threading.Event()
        self._hook = None
        self._hook_proc = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        if user32:
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if user32 and self._tid:
            try:
                user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:
                pass

    def _run(self) -> None:
        if not user32 or not kernel32:
            return
        self._tid = kernel32.GetCurrentThreadId()
        mods, vk = parse_hotkey(self._hotkey)
        user32.RegisterHotKey(None, 1, mods, vk)

        HOOKPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM
        )

        def _ll_cb(nCode: int, wParam: int, lParam: int) -> int:
            if nCode >= 0 and wParam in (WM_KEYDOWN, WM_SYSKEYDOWN) and self._is_recording():
                kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if kb.vkCode in (VK_SPACE, VK_RETURN):
                    threading.Thread(target=self._on_finish, daemon=True).start()
                    return 1
                if kb.vkCode == VK_ESCAPE:
                    threading.Thread(target=self._on_cancel, daemon=True).start()
                    return 1
            return user32.CallNextHookEx(self._hook, nCode, wParam, lParam)

        self._hook_proc = HOOKPROC(_ll_cb)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        self._hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc, None, 0)

        msg = wt.MSG()
        try:
            while not self._stop.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == 1:
                    threading.Thread(target=self._on_toggle, daemon=True).start()
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self._hook:
                user32.UnhookWindowsHookEx(self._hook)
                self._hook = None
            user32.UnregisterHotKey(None, 1)
