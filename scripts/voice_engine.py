#!/usr/bin/env python3
"""Cross-platform streaming voice transcription engine (Antigravity daemon + Gemini Cloud API)."""

import base64
import http.client
import io
import json
import os
import queue
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_capture import SAMPLE_RATE, AudioCapture, create_audio_capture
from daemon_discovery import CONFIG_DIR, discover_antigravity_daemon, load_gemini_api_key
from i18n import resolve_lang, tr

SETTINGS_FILE = CONFIG_DIR / "settings.json"
LOG_DIR = Path(tempfile.gettempdir()) / "fcitx5-agy-voice"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "backend.log"
CONTEXT_DEBUG_LOG = LOG_DIR / "context_debug.log"

DEFAULT_SETTINGS = {
    "hotkey": "Control+Alt+M",
    "language": "auto",
    "provider": "auto",  # "auto" | "antigravity" | "gemini_api"
    "gemini_model": "gemini-2.5-flash",
    "gemini_api_base": "https://generativelanguage.googleapis.com",
    "auto_stop_silence": False,
    "silence_duration_ms": 1500,
    "finalize_timeout_sec": 4.5,
    "context_atspi": True,
    "context_surrounding": True,
    "context_max_chars": 800,
    "debug_context": False,
    "show_floating_ui": True,
    "overlay_opacity": 0.92,
    "overlay_blur": False,
    "mouse_control_mode": "off",
    "copy_on_unfocused": True,
}


def log(msg: str) -> None:
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except OSError:
        pass


def log_context_debug(report: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    block = f"=== [{ts}] ===\n{report}\n\n"
    try:
        with CONTEXT_DEBUG_LOG.open("a", encoding="utf-8") as f:
            f.write(block)
    except OSError:
        pass
    if sys.platform.startswith("linux"):
        try:
            subprocess.run(
                ["logger", "-t", "agy-voice-context", "--", report],
                timeout=1.0,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass


def load_settings() -> dict:
    cfg = dict(DEFAULT_SETTINGS)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if SETTINGS_FILE.is_file():
        try:
            loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception as e:
            log(f"settings.json parse error: {e}")
    else:
        try:
            SETTINGS_FILE.write_text(
                json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        except OSError:
            pass
    return cfg


def load_user_phrases() -> str:
    p = CONFIG_DIR / "phrases.txt"
    if not p.is_file():
        return ""
    lines = [
        ln.strip()
        for ln in p.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    return "\n".join(lines)[:4000]


def _trim_utf8_head(text: str, max_bytes: int) -> str:
    if max_bytes <= 0 or not text:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _trim_utf8_tail(text: str, max_bytes: int) -> str:
    if max_bytes <= 0 or not text:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[-max_bytes:].decode("utf-8", errors="ignore")


def _dedup_win_against_pre(win_txt: str, pre: str) -> str:
    norm_pre = " ".join(pre.split())
    if not norm_pre:
        return win_txt
    kept = []
    for ln in win_txt.splitlines():
        body = ln
        for pfx in ("[focused] ", "[input] "):
            if body.startswith(pfx):
                body = body[len(pfx):]
                break
        if " ".join(body.split()) == norm_pre:
            continue
        kept.append(ln)
    return "\n".join(kept)


def _pack_antigravity_cursor_fields(
    pre: str, post: str, win_txt: str, phrases: str
) -> tuple[str, str]:
    """Pack AT-SPI2 context and phrases into pre/postCursorText within language_server limits.

    When Antigravity's server-side `enable-dictation-rework` flag is off, language_server
    ignores `StartAudioTranscriptionRequest.context` and only forwards `preCursorText`
    (tail 2000 UTF-8 bytes) and `postCursorText` (head 1000 UTF-8 bytes).
    """
    pre_out = _trim_utf8_tail(pre, 600)
    cleaned_win = _dedup_win_against_pre(win_txt, pre_out) if win_txt else ""
    if cleaned_win:
        sep = "\n\n"
        budget = 2000 - len(pre_out.encode("utf-8")) - len(sep.encode("utf-8"))
        if budget > 32:
            packed_win = _trim_utf8_head(cleaned_win, budget)
            pre_out = f"{packed_win}{sep}{pre_out}" if pre_out else f"{packed_win}{sep}"

    post_out = _trim_utf8_head(post, 400)
    if phrases:
        sep = "\n\n"
        budget = 1000 - len(post_out.encode("utf-8")) - len(sep.encode("utf-8"))
        if budget > 16:
            packed_phrases = _trim_utf8_head(phrases, budget)
            post_out = f"{post_out}{sep}{packed_phrases}" if post_out else f"{sep}{packed_phrases}"

    return pre_out, post_out


def format_user_error(err: str, lang: str) -> str:
    low = err.lower()
    if "concurrent audio stream limit" in low:
        return tr("err_concurrent", lang)
    if any(
        k in low
        for k in (
            "resource_exhausted",
            "resourceexhausted",
            "exhausted your capacity",
            "daily voice dictation limit",
            "quota",
            "http 429",
        )
    ):
        m = re.search(r"reset\s+after\s+([0-9]+[hms](?:[0-9]+[ms])?)", err, re.IGNORECASE)
        if m:
            return tr("err_quota_reset", lang, reset=m.group(1))
        return tr("err_quota", lang)
    if "timed out" in low or "timeout" in low:
        return tr("err_timeout", lang)
    return err[:120]


def read_exact(stream, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        if stream is None or getattr(stream, "fp", None) is None:
            return bytes(buf)
        chunk = stream.read(n - len(buf))
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
    return bytes(buf)


def collect_session_context(
    settings: dict,
    pre: str,
    post: str,
    provider_label: str,
    context_collector: Callable[[int], dict] | None = None,
) -> tuple[str, str]:
    diag: dict | None = None
    win_txt = ""
    if settings.get("context_atspi", True) and context_collector is not None:
        max_c = int(settings.get("context_max_chars", 800))
        try:
            diag = context_collector(max_c)
            win_txt = str(diag.get("text", "") or "")
            if win_txt:
                log(f"collected window context ({len(win_txt)} chars)")
        except Exception as e:
            diag = {"error": str(e), "text": ""}

    phrases = load_user_phrases()
    if settings.get("debug_context", False):
        lines = [
            f"provider: {provider_label}",
            f"pre_cursor ({len(pre)}c): {pre!r}",
            f"post_cursor ({len(post)}c): {post!r}",
            f"phrases ({len(phrases)}c): {phrases!r}",
        ]
        if diag is not None:
            lines.extend([
                f"a11y.IsEnabled: {diag.get('a11y_is_enabled', 'n/a')}",
                f"a11y.elapsed_ms: {diag.get('elapsed_ms', 0)}, nodes_visited: {diag.get('nodes_visited', 0)}",
                f"a11y.active_app: {diag.get('active_app', '')!r}, active_window: {diag.get('active_window', '')!r}",
                f"a11y.error: {diag.get('error', '')!r}",
                f"a11y.text ({len(win_txt)}c):\n{win_txt}",
            ])
        else:
            lines.append("a11y: disabled or unavailable")
        log_context_debug("\n".join(lines))
    return win_txt, phrases


class SessionCallbacks:
    def __init__(
        self,
        on_recording: Callable[[str], None] | None = None,
        on_partial: Callable[[str], None] | None = None,
        on_finalizing: Callable[[str], None] | None = None,
        on_final: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_idle: Callable[[], None] | None = None,
    ) -> None:
        self.on_recording = on_recording or (lambda _t: None)
        self.on_partial = on_partial or (lambda _t: None)
        self.on_finalizing = on_finalizing or (lambda _t: None)
        self.on_final = on_final or (lambda _t: None)
        self.on_error = on_error or (lambda _t: None)
        self.on_idle = on_idle or (lambda: None)


class BaseVoiceSession:
    def __init__(
        self,
        settings: dict,
        pre: str,
        post: str,
        callbacks: SessionCallbacks,
        context_collector: Callable[[int], dict] | None = None,
    ) -> None:
        self.settings = settings
        self.lang = resolve_lang(settings)
        self.callbacks = callbacks
        self.context_collector = context_collector
        self.pre = pre[-200:] if settings.get("context_surrounding", True) else ""
        self.post = post[:200] if settings.get("context_surrounding", True) else ""
        self.finalize_timeout = float(settings.get("finalize_timeout_sec", 4.5))

        self.stop_event = threading.Event()
        self.cancel_event = threading.Event()
        self.done_event = threading.Event()
        self.capture: AudioCapture | None = None

    def _start_capture(self) -> bool:
        try:
            self.capture = create_audio_capture()
            self.capture.start()
            log(f"audio capture started ({type(self.capture).__name__})")
            return True
        except Exception as e:
            log(f"audio capture start error: {e}")
            msg = tr("err_recorder", self.lang, err=e)
            self.callbacks.on_error(msg)
            return False

    def _stop_capture(self) -> None:
        cap = self.capture
        if cap is not None:
            try:
                cap.stop()
            except Exception:
                pass


class AntigravityVoiceSession(BaseVoiceSession):
    def __init__(
        self,
        settings: dict,
        pre: str,
        post: str,
        callbacks: SessionCallbacks,
        addr: str,
        token: str,
        source: str,
        context_collector: Callable[[int], dict] | None = None,
    ) -> None:
        super().__init__(settings, pre, post, callbacks, context_collector)
        self.addr = addr
        self.token = token
        self.source = source

        self.ready_event = threading.Event()
        self.audio_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=200)

        self._lock = threading.Lock()
        self._end_sent = False
        self._final_emitted = False
        self._finalize_timer: threading.Timer | None = None

        self.session_id: str | None = None
        self.last_seq: int = -1
        self.final_parts: list[str] = []
        self.latest_draft: str = ""
        self.error_msg: str | None = None
        self.conn: http.client.HTTPConnection | None = None

    def _headers(self, content_type: str) -> dict[str, str]:
        return {
            "Content-Type": content_type,
            "Connect-Protocol-Version": "1",
            "x-codeium-csrf-token": self.token,
        }

    def _post_json(self, method: str, body: dict, timeout: float = 3.0) -> None:
        req = urllib.request.Request(
            f"http://{self.addr}/exa.language_server_pb.LanguageServerService/{method}",
            data=json.dumps(body).encode("utf-8"),
            headers=self._headers("application/json"),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()

    def _combined_text(self) -> str:
        with self._lock:
            parts = list(self.final_parts)
            if self.latest_draft:
                parts.append(self.latest_draft)
        return "".join(parts).strip()

    def _emit_final_once(self) -> None:
        with self._lock:
            if self._final_emitted or self.cancel_event.is_set():
                return
            self._final_emitted = True
            if self._finalize_timer:
                self._finalize_timer.cancel()
                self._finalize_timer = None
        final_text = self._combined_text()
        log(f"emitting FINAL ({len(final_text)} chars)")
        self.callbacks.on_final(final_text)
        self.callbacks.on_idle()

    def _close_conn_safely(self) -> None:
        conn = self.conn
        if conn is not None:
            try:
                sock = conn.sock
                if sock is not None:
                    sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except Exception:
                pass

    def _send_end_session_once(self) -> None:
        with self._lock:
            if self._end_sent or not self.session_id:
                return
            self._end_sent = True
            sid = self.session_id
            last_seq = self.last_seq
        try:
            body: dict = {"sessionId": sid}
            if last_seq >= 0:
                body["lastSequenceNumber"] = last_seq
            self._post_json("EndAudioSession", body, timeout=2.5)
            log(f"EndAudioSession sent for {sid} (last_seq={last_seq})")
        except Exception as e:
            log(f"EndAudioSession error: {e}")

    def start(self) -> None:
        if not self._start_capture():
            self.cancel()
            return
        self.callbacks.on_recording(tr("listening", self.lang))
        threading.Thread(target=self._capture_thread, daemon=True).start()
        threading.Thread(target=self._stream_thread, daemon=True).start()
        threading.Thread(target=self._sender_thread, daemon=True).start()

    def stop(self) -> None:
        if self.stop_event.is_set():
            return
        self.stop_event.set()
        self._stop_capture()
        self.callbacks.on_finalizing(tr("processing", self.lang))

        def _on_finalize_timeout() -> None:
            if not self.done_event.is_set() and not self.cancel_event.is_set():
                log(f"finalize timeout ({self.finalize_timeout}s); forcing FINAL")
                self._send_end_session_once()
                self._emit_final_once()
                self._close_conn_safely()

        with self._lock:
            self._finalize_timer = threading.Timer(self.finalize_timeout, _on_finalize_timeout)
            self._finalize_timer.daemon = True
            self._finalize_timer.start()

    def cancel(self, sync: bool = False) -> None:
        self.cancel_event.set()
        self.stop_event.set()
        with self._lock:
            if self._finalize_timer:
                self._finalize_timer.cancel()
                self._finalize_timer = None
        self._stop_capture()
        try:
            self.audio_queue.put_nowait(None)
        except queue.Full:
            pass
        self.callbacks.on_idle()

        def _graceful_teardown() -> None:
            self._send_end_session_once()
            if not self.done_event.wait(timeout=1.2):
                self._close_conn_safely()
            self.done_event.set()

        if sync:
            _graceful_teardown()
        else:
            threading.Thread(target=_graceful_teardown, daemon=True).start()

    def _capture_thread(self) -> None:
        cap = self.capture
        if cap is None:
            try:
                self.audio_queue.put_nowait(None)
            except queue.Full:
                pass
            return
        try:
            while not self.stop_event.is_set() and not self.cancel_event.is_set():
                data = cap.read_chunk()
                if not data:
                    break
                try:
                    self.audio_queue.put_nowait(data)
                except queue.Full:
                    try:
                        self.audio_queue.get_nowait()
                        self.audio_queue.put_nowait(data)
                    except queue.Empty:
                        pass
        except Exception as e:
            log(f"capture error: {e}")
        finally:
            self._stop_capture()
            try:
                self.audio_queue.put(None, timeout=1.0)
            except queue.Full:
                pass

    def _open_stream(self, envelope: bytes):
        host, port_s = self.addr.rsplit(":", 1)
        self.conn = http.client.HTTPConnection(host, int(port_s), timeout=20)
        self.conn.request(
            "POST",
            "/exa.language_server_pb.LanguageServerService/StreamAudioTranscription",
            body=envelope,
            headers=self._headers("application/connect+json"),
        )
        return self.conn.getresponse()

    def _stream_thread(self) -> None:
        try:
            auto_stop = bool(self.settings.get("auto_stop_silence", False))
            req_obj: dict = {
                "mimeType": f"audio/pcm;rate={SAMPLE_RATE}",
                "continuous": not auto_stop,
            }
            if auto_stop:
                req_obj["silenceDurationMs"] = int(self.settings.get("silence_duration_ms", 1500))
            win_txt, phrases = collect_session_context(
                self.settings, self.pre, self.post, f"antigravity ({self.source})", self.context_collector
            )
            pre_wire, post_wire = _pack_antigravity_cursor_fields(
                self.pre, self.post, win_txt, phrases
            )
            if pre_wire:
                req_obj["preCursorText"] = pre_wire
            if post_wire:
                req_obj["postCursorText"] = post_wire

            contexts: list[dict[str, str]] = []
            if win_txt:
                contexts.append({"target": "dialogue_history/agent_response", "text": win_txt})
            if phrases:
                contexts.append({"target": "user_added_phrases", "text": phrases})
            if self.pre:
                contexts.append({"target": "pre_cursor_text", "text": self.pre})
            if self.post:
                contexts.append({"target": "post_cursor_text", "text": self.post})
            if contexts:
                req_obj["context"] = contexts
            if win_txt or phrases:
                log(
                    f"context payload: pre={len(pre_wire.encode('utf-8'))}B, "
                    f"post={len(post_wire.encode('utf-8'))}B, entries={len(contexts)}"
                )

            langs = os.environ.get("LANGUAGE_CODES", "")
            if langs:
                req_obj["languageCodes"] = [x.strip() for x in langs.split(",") if x.strip()]

            payload = json.dumps(req_obj).encode("utf-8")
            envelope = struct.pack(">BI", 0, len(payload)) + payload

            try:
                resp = self._open_stream(envelope)
                if resp.status in (401, 403):
                    resp.read(256)
                    raise ConnectionError(f"HTTP {resp.status}")
            except (OSError, http.client.HTTPException, ConnectionError) as first_err:
                log(f"initial stream open failed ({first_err}); retrying daemon auto-discovery")
                self._close_conn_safely()
                new_addr, new_tok, new_src = discover_antigravity_daemon()
                if not new_addr or not new_tok:
                    raise first_err
                self.addr, self.token, self.source = new_addr, new_tok, new_src
                resp = self._open_stream(envelope)

            if resp.status != 200:
                err_body = resp.read(256).decode("utf-8", errors="replace")
                raise RuntimeError(f"HTTP {resp.status}: {err_body}")

            while not self.cancel_event.is_set():
                hdr = read_exact(resp, 5)
                if len(hdr) < 5:
                    break
                flags, length = struct.unpack(">BI", hdr)
                frame = read_exact(resp, length) if length else b"{}"
                if flags & 0x02:
                    end_obj = json.loads(frame.decode("utf-8", errors="replace"))
                    if "error" in end_obj:
                        err = end_obj["error"]
                        raise RuntimeError(f"{err.get('code', 'error')}: {err.get('message', '')}")
                    break

                msg = json.loads(frame.decode("utf-8", errors="replace"))
                if "ready" in msg:
                    self.session_id = msg["ready"].get("sessionId")
                    log(f"session ready: {self.session_id} (queued_chunks={self.audio_queue.qsize()})")
                    self.ready_event.set()
                    if self.cancel_event.is_set():
                        self._send_end_session_once()
                        break
                elif "transcription" in msg:
                    t = msg["transcription"]
                    txt = t.get("text", "")
                    is_final = bool(t.get("isFinal", False))
                    with self._lock:
                        if is_final:
                            if txt:
                                self.final_parts.append(txt)
                            self.latest_draft = ""
                        else:
                            self.latest_draft = txt
                    combined = self._combined_text()
                    if combined and not self.cancel_event.is_set() and not self.stop_event.is_set():
                        self.callbacks.on_partial(combined)
                elif "complete" in msg:
                    log("received complete frame")
                    break
                elif "goAway" in msg:
                    break

            if not self.cancel_event.is_set():
                self._emit_final_once()
        except Exception as e:
            if not self.cancel_event.is_set() and not self._final_emitted:
                log(f"stream error: {e}")
                self.error_msg = str(e)
                self.ready_event.set()
                self.callbacks.on_error(format_user_error(str(e), self.lang))
            else:
                log(f"stream closed cleanly after stop/cancel ({type(e).__name__})")
        finally:
            self.stop_event.set()
            self.ready_event.set()
            self._stop_capture()
            self._send_end_session_once()
            self._close_conn_safely()
            with self._lock:
                if self._finalize_timer:
                    self._finalize_timer.cancel()
                    self._finalize_timer = None
            self.done_event.set()

    def _sender_thread(self) -> None:
        if not self.ready_event.wait(timeout=8.0):
            if not self.cancel_event.is_set():
                self.callbacks.on_error(tr("err_connect_timeout", self.lang))
            self.cancel()
            return
        if self.error_msg or not self.session_id or self.cancel_event.is_set():
            return

        seq = 0
        try:
            while not self.cancel_event.is_set():
                try:
                    chunk = self.audio_queue.get(timeout=0.2)
                except queue.Empty:
                    if self.stop_event.is_set():
                        break
                    continue
                if chunk is None:
                    break
                self._post_json(
                    "SendAudioChunk",
                    {
                        "sessionId": self.session_id,
                        "data": base64.b64encode(chunk).decode("ascii"),
                        "sequenceNumber": seq,
                    },
                    timeout=5.0,
                )
                self.last_seq = seq
                seq += 1
        except Exception as e:
            if not self.cancel_event.is_set():
                log(f"sender error: {e}")
        finally:
            if self.session_id:
                self._send_end_session_once()


class GeminiApiVoiceSession(BaseVoiceSession):
    def __init__(
        self,
        settings: dict,
        pre: str,
        post: str,
        callbacks: SessionCallbacks,
        api_key: str,
        context_collector: Callable[[int], dict] | None = None,
    ) -> None:
        super().__init__(settings, pre, post, callbacks, context_collector)
        self.api_key = api_key
        self.model = str(settings.get("gemini_model", "gemini-2.5-flash") or "gemini-2.5-flash").strip()
        self.api_base = str(
            settings.get("gemini_api_base", "https://generativelanguage.googleapis.com")
            or "https://generativelanguage.googleapis.com"
        ).rstrip("/")
        self._pcm_chunks: list[bytes] = []
        self._context_ready = threading.Event()
        self._win_txt = ""
        self._phrases = ""

    def start(self) -> None:
        if not self._start_capture():
            self.cancel()
            return
        self.callbacks.on_recording(tr("listening", self.lang))
        threading.Thread(target=self._context_thread, daemon=True).start()
        threading.Thread(target=self._capture_and_transcribe_thread, daemon=True).start()

    def stop(self) -> None:
        if self.stop_event.is_set():
            return
        self.stop_event.set()
        self._stop_capture()
        self.callbacks.on_finalizing(tr("processing", self.lang))

    def cancel(self, sync: bool = False) -> None:
        self.cancel_event.set()
        self.stop_event.set()
        self._stop_capture()
        self.callbacks.on_idle()
        if sync:
            self.done_event.wait(timeout=1.5)
        self.done_event.set()

    def _context_thread(self) -> None:
        try:
            self._win_txt, self._phrases = collect_session_context(
                self.settings, self.pre, self.post, f"gemini_api ({self.model})", self.context_collector
            )
        finally:
            self._context_ready.set()

    def _build_prompt(self) -> str:
        parts = [
            "Transcribe the user's speech accurately into clean text ready to insert directly into an input box.",
            "Output ONLY the transcribed text with natural punctuation. Do not add explanations, quotes, or prefixes.",
            "Keep the original spoken language (e.g. Chinese, English, or mixed code/terms).",
        ]
        if self._phrases:
            parts.append(f"Preferred terms / spellings:\n{self._phrases}")
        if self.pre or self.post:
            parts.append(f"Text around cursor: before={self.pre!r}, after={self.post!r}")
        if self._win_txt:
            parts.append(f"Active window context:\n{self._win_txt}")
        return "\n\n".join(parts)

    def _pcm_to_wav_b64(self, pcm: bytes) -> str:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm)
        return base64.b64encode(buf.getvalue()).decode("ascii")

    def _capture_and_transcribe_thread(self) -> None:
        try:
            cap = self.capture
            if cap is not None:
                while not self.stop_event.is_set() and not self.cancel_event.is_set():
                    data = cap.read_chunk()
                    if not data:
                        break
                    self._pcm_chunks.append(data)
            self._stop_capture()

            if self.cancel_event.is_set():
                return

            pcm = b"".join(self._pcm_chunks)
            if len(pcm) < SAMPLE_RATE // 4:
                self.callbacks.on_final("")
                self.callbacks.on_idle()
                return

            self._context_ready.wait(timeout=0.5)
            wav_b64 = self._pcm_to_wav_b64(pcm)
            body = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": self._build_prompt()},
                            {"inline_data": {"mime_type": "audio/wav", "data": wav_b64}},
                        ],
                    }
                ],
                "generationConfig": {"temperature": 0.0},
            }
            url = f"{self.api_base}/v1beta/models/{self.model}:generateContent"
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.api_key,
                },
                method="POST",
            )
            timeout = max(6.0, self.finalize_timeout + 4.0)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_obj = json.loads(resp.read().decode("utf-8", errors="replace"))

            if self.cancel_event.is_set():
                return

            text_parts = []
            for cand in resp_obj.get("candidates", []):
                for part in cand.get("content", {}).get("parts", []):
                    if "text" in part:
                        text_parts.append(part["text"])
            final_text = "".join(text_parts).strip()
            log(f"gemini_api FINAL ({len(final_text)} chars)")
            self.callbacks.on_final(final_text)
            self.callbacks.on_idle()
        except urllib.error.HTTPError as e:
            if not self.cancel_event.is_set():
                log(f"gemini_api HTTP {e.code}")
                self.callbacks.on_error(format_user_error(f"Gemini API HTTP {e.code}", self.lang))
        except Exception as e:
            if not self.cancel_event.is_set():
                log(f"gemini_api error: {e}")
                self.callbacks.on_error(format_user_error(str(e), self.lang))
        finally:
            self._stop_capture()
            self.done_event.set()


def create_voice_session(
    pre: str,
    post: str,
    callbacks: SessionCallbacks,
    context_collector: Callable[[int], dict] | None = None,
) -> BaseVoiceSession | None:
    settings = load_settings()
    lang = resolve_lang(settings)
    provider = str(settings.get("provider", "auto") or "auto").strip().lower()

    if provider in ("auto", "antigravity"):
        addr, token, source = discover_antigravity_daemon()
        if addr and token:
            log(f"selected provider=antigravity via {source}")
            return AntigravityVoiceSession(
                settings, pre, post, callbacks, addr, token, source, context_collector
            )
        if provider == "antigravity":
            callbacks.on_error(tr("err_no_backend", lang))
            return None

    api_key = load_gemini_api_key(settings)
    if api_key:
        log(f"selected provider=gemini_api (model={settings.get('gemini_model', 'gemini-2.5-flash')})")
        return GeminiApiVoiceSession(settings, pre, post, callbacks, api_key, context_collector)

    msg = tr("err_no_gemini_key", lang) if provider == "gemini_api" else tr("err_no_backend", lang)
    callbacks.on_error(msg)
    return None
