#!/usr/bin/env python3
"""Fcitx5 stdin/stdout backend wrapper powered by the shared cross-platform voice_engine."""

import atexit
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from atspi_context import collect_active_window_context_debug
from i18n import resolve_lang, tr
from voice_engine import (
    BaseVoiceSession,
    SessionCallbacks,
    create_voice_session,
    load_settings,
    log,
)

UI_SOCK = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "fcitx5-agy-voice-ui.sock"
_EMIT_LOCK = threading.Lock()


def escape_field(s: str) -> str:
    return (
        s.replace("\\", "\\\\")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def unescape_field(s: str) -> str:
    out = []
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            out.append({"t": "\t", "n": "\n", "r": "\r"}.get(nxt, nxt))
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def emit(kind: str, text: str = "") -> None:
    with _EMIT_LOCK:
        sys.stdout.write(f"{kind}\t{escape_field(text)}\n")
        sys.stdout.flush()


def notify_ui(event_type: str, text: str = "") -> None:
    if not UI_SOCK.exists():
        return
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.setblocking(False)
        payload = json.dumps({"type": event_type, "text": text}, ensure_ascii=False).encode("utf-8")
        sock.sendto(payload[:60000], str(UI_SOCK))
        sock.close()
    except OSError:
        pass


def copy_to_clipboard_and_notify(text: str, lang: str) -> None:
    try:
        subprocess.run(["wl-copy"], input=text.encode("utf-8"), timeout=2.0, check=False)
        preview = text if len(text) <= 40 else text[:40] + "..."
        subprocess.run(
            ["notify-send", "-a", "Antigravity Voice", tr("copied_title", lang), preview],
            timeout=2.0,
            check=False,
        )
        log(f"copied unfocused transcript ({len(text)} chars) to clipboard")
    except Exception as e:
        log(f"clipboard fallback failed: {e}")


def _fcitx_callbacks() -> SessionCallbacks:
    return SessionCallbacks(
        on_recording=lambda t: notify_ui("recording", t),
        on_partial=lambda t: (emit("PARTIAL", t), notify_ui("partial", t)),
        on_finalizing=lambda t: notify_ui("finalizing", t),
        on_final=lambda t: emit("FINAL", t),
        on_error=lambda t: (emit("ERROR", t), notify_ui("error", t)),
        on_idle=lambda: notify_ui("idle", ""),
    )


def _atspi_collector(max_chars: int) -> dict:
    return collect_active_window_context_debug(max_chars=max_chars, timeout_ms=650)


_CURRENT_SESSION: BaseVoiceSession | None = None


def _cleanup_on_exit(*_args) -> None:
    global _CURRENT_SESSION
    s = _CURRENT_SESSION
    if s and not s.done_event.is_set():
        log("cleanup_on_exit: gracefully ending active session")
        s.cancel(sync=True)


def run_cli_test(seconds: float) -> int:
    s = create_voice_session("", "", _fcitx_callbacks(), _atspi_collector)
    if not s:
        return 1
    s.start()
    time.sleep(seconds)
    s.stop()
    s.done_event.wait(timeout=12.0)
    return 0


def main() -> None:
    global _CURRENT_SESSION
    load_settings()
    if len(sys.argv) >= 3 and sys.argv[1] == "--test-seconds":
        sys.exit(run_cli_test(float(sys.argv[2])))

    atexit.register(_cleanup_on_exit)
    signal.signal(signal.SIGTERM, lambda *_: (_cleanup_on_exit(), sys.exit(0)))

    log("backend worker v3.1 (shared voice_engine) started")
    for raw in sys.stdin:
        line = raw.rstrip("\r\n")
        if not line:
            continue
        parts = line.split("\t")
        cmd = parts[0]
        if cmd == "START":
            if _CURRENT_SESSION and not _CURRENT_SESSION.done_event.is_set():
                _CURRENT_SESSION.cancel(sync=True)
            pre = unescape_field(parts[1]) if len(parts) > 1 else ""
            post = unescape_field(parts[2]) if len(parts) > 2 else ""
            _CURRENT_SESSION = create_voice_session(pre, post, _fcitx_callbacks(), _atspi_collector)
            if _CURRENT_SESSION:
                _CURRENT_SESSION.start()
        elif cmd == "STOP":
            if _CURRENT_SESSION:
                _CURRENT_SESSION.stop()
        elif cmd == "CANCEL":
            if _CURRENT_SESSION:
                _CURRENT_SESSION.cancel(sync=False)
        elif cmd == "CLIPBOARD":
            txt = unescape_field(parts[1]) if len(parts) > 1 else ""
            if txt:
                copy_to_clipboard_and_notify(txt, resolve_lang(load_settings()))

    _cleanup_on_exit()


if __name__ == "__main__":
    main()
