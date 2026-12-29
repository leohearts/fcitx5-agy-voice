#!/usr/bin/env python3
"""Zero-latency streaming audio backend with Antigravity daemon auto-discovery and Gemini Cloud API fallback."""

import atexit
import base64
import http.client
import io
import json
import os
import queue
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from atspi_context import collect_active_window_context_debug
from daemon_discovery import discover_antigravity_daemon, load_gemini_api_key
from i18n import resolve_lang, tr

CONFIG_DIR = Path.home() / ".config" / "fcitx5-agy-voice"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
LOG_DIR = Path("/tmp/fcitx5-agy-voice")
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "backend.log"
CONTEXT_DEBUG_LOG = LOG_DIR / "context_debug.log"
UI_SOCK = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "fcitx5-agy-voice-ui.sock"

SAMPLE_RATE = 16000
CHUNK_BYTES = 3200  # 100ms of 16kHz 16-bit mono PCM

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


def log_context_debug(report: str) -> None:
    """Write detailed context capture diagnostics to both systemd user journal and a log file."""
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    block = f"=== [{ts}] ===\n{report}\n\n"
    try:
        with CONTEXT_DEBUG_LOG.open("a", encoding="utf-8") as f:
            f.write(block)
    except OSError:
        pass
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


def log(msg: str) -> None:
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except OSError:
        pass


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


_EMIT_LOCK = threading.Lock()


def emit(kind: str, text: str = "") -> None:
    with _EMIT_LOCK:
        sys.stdout.write(f"{kind}\t{escape_field(text)}\n")
        sys.stdout.flush()


def notify_ui(event_type: str, text: str = "", extra: dict | None = None) -> None:
    if not UI_SOCK.exists():
        return
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.setblocking(False)
        obj: dict = {"type": event_type, "text": text}
        if extra:
            obj.update(extra)
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        sock.sendto(payload[:60000], str(UI_SOCK))
        sock.close()
    except OSError:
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


def format_user_error(err: str, lang: str) -> str:
    if "Concurrent audio stream limit" in err:
        return tr("err_concurrent", lang)
    if "timed out" in err.lower() or "timeout" in err.lower():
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


def collect_session_context(settings: dict, pre: str, post: str, provider_label: str) -> tuple[str, str]:
    """Collect AT-SPI2 window context + user phrases and emit debug diagnostics when enabled."""
    atspi_diag: dict | None = None
    atspi_txt = ""
    if settings.get("context_atspi", True):
        max_c = int(settings.get("context_max_chars", 800))
        atspi_diag = collect_active_window_context_debug(max_chars=max_c, timeout_ms=220)
        atspi_txt = atspi_diag.get("text", "")
        if atspi_txt:
            log(f"collected AT-SPI2 context ({len(atspi_txt)} chars)")

    phrases = load_user_phrases()
    if settings.get("debug_context", False):
        lines = [
            f"provider: {provider_label}",
            f"pre_cursor ({len(pre)}c): {pre!r}",
            f"post_cursor ({len(post)}c): {post!r}",
            f"phrases ({len(phrases)}c): {phrases!r}",
        ]
        if atspi_diag is not None:
            lines.extend([
                f"atspi.IsEnabled: {atspi_diag.get('a11y_is_enabled')}",
                f"atspi.elapsed_ms: {atspi_diag.get('elapsed_ms')}, nodes_visited: {atspi_diag.get('nodes_visited')}",
                f"atspi.apps_seen: {', '.join(atspi_diag.get('apps_seen', []))}",
                f"atspi.active_app: {atspi_diag.get('active_app')!r}, active_window: {atspi_diag.get('active_window')!r}",
                f"atspi.error: {atspi_diag.get('error')!r}",
                f"atspi.text ({len(atspi_txt)}c):\n{atspi_txt}",
            ])
        else:
            lines.append("atspi: disabled in settings")
        log_context_debug("\n".join(lines))
    return atspi_txt, phrases


class BaseVoiceSession:
    def __init__(self, settings: dict, pre: str, post: str) -> None:
        self.settings = settings
        self.lang = resolve_lang(settings)
        self.pre = pre[-200:] if settings.get("context_surrounding", True) else ""
        self.post = post[:200] if settings.get("context_surrounding", True) else ""
        self.finalize_timeout = float(settings.get("finalize_timeout_sec", 4.5))

        self.stop_event = threading.Event()
        self.cancel_event = threading.Event()
        self.done_event = threading.Event()
        self.rec_proc: subprocess.Popen | None = None

    def _spawn_recorder(self) -> bool:
        cmd = [
            "parecord",
            "--raw",
            "--format=s16le",
            f"--rate={SAMPLE_RATE}",
            "--channels=1",
            "--latency-msec=80",
        ]
        try:
            self.rec_proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            log("parecord started immediately (0ms pre-buffer)")
            return True
        except Exception as e:
            log(f"parecord spawn error: {e}")
            msg = tr("err_recorder", self.lang, err=e)
            emit("ERROR", msg)
            notify_ui("error", msg)
            return False

    def _terminate_recorder(self) -> None:
        proc = self.rec_proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass


class AntigravityVoiceSession(BaseVoiceSession):
    """Streaming session talking to the auto-discovered local Antigravity language_server."""

    def __init__(self, settings: dict, pre: str, post: str, addr: str, token: str, source: str) -> None:
        super().__init__(settings, pre, post)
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
        emit("FINAL", final_text)
        notify_ui("idle", "")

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
        if not self._spawn_recorder():
            self.cancel()
            return
        notify_ui("recording", tr("listening", self.lang))
        threading.Thread(target=self._capture_thread, daemon=True).start()
        threading.Thread(target=self._stream_thread, daemon=True).start()
        threading.Thread(target=self._sender_thread, daemon=True).start()

    def stop(self) -> None:
        if self.stop_event.is_set():
            return
        self.stop_event.set()
        self._terminate_recorder()
        notify_ui("finalizing", tr("processing", self.lang))

        def _on_finalize_timeout() -> None:
            if not self.done_event.is_set() and not self.cancel_event.is_set():
                log(f"finalize timeout ({self.finalize_timeout}s) reached; forcing FINAL and closing stream")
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
        self._terminate_recorder()
        try:
            self.audio_queue.put_nowait(None)
        except queue.Full:
            pass
        notify_ui("idle", "")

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
        proc = self.rec_proc
        if not proc or not proc.stdout:
            try:
                self.audio_queue.put_nowait(None)
            except queue.Full:
                pass
            return
        try:
            while not self.stop_event.is_set() and not self.cancel_event.is_set():
                data = proc.stdout.read(CHUNK_BYTES)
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
            self._terminate_recorder()
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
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
            if self.pre:
                req_obj["preCursorText"] = self.pre
            if self.post:
                req_obj["postCursorText"] = self.post

            atspi_txt, phrases = collect_session_context(
                self.settings, self.pre, self.post, f"antigravity ({self.source})"
            )
            contexts: list[dict[str, str]] = []
            if atspi_txt:
                contexts.append({"target": "dialogue_history/agent_response", "text": atspi_txt})
            if phrases:
                contexts.append({"target": "user_added_phrases", "text": phrases})
            if contexts:
                req_obj["context"] = contexts

            langs = os.environ.get("LANGUAGE_CODES", "")
            if langs:
                req_obj["languageCodes"] = [x.strip() for x in langs.split(",") if x.strip()]

            payload = json.dumps(req_obj).encode("utf-8")
            envelope = struct.pack(">BI", 0, len(payload)) + payload

            # Auto-rediscover once if the cached/initial port refused or rejected auth.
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
                log(f"rediscovered Antigravity daemon: {new_src}")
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
                    log(f"transcription update isFinal={is_final} chars={len(txt)}")
                    with self._lock:
                        if is_final:
                            if txt:
                                self.final_parts.append(txt)
                            self.latest_draft = ""
                        else:
                            self.latest_draft = txt
                    combined = self._combined_text()
                    if combined and not self.cancel_event.is_set() and not self.stop_event.is_set():
                        emit("PARTIAL", combined)
                        notify_ui("partial", combined)
                elif "complete" in msg:
                    log("received complete frame")
                    break
                elif "goAway" in msg:
                    log(f"received goAway: {msg['goAway']}")
                    break

            if not self.cancel_event.is_set():
                self._emit_final_once()
        except Exception as e:
            if not self.cancel_event.is_set() and not self._final_emitted:
                log(f"stream error: {e}")
                self.error_msg = str(e)
                self.ready_event.set()
                user_err = format_user_error(str(e), self.lang)
                emit("ERROR", user_err)
                notify_ui("error", user_err)
            else:
                log(f"stream closed cleanly after stop/cancel ({type(e).__name__})")
        finally:
            self.stop_event.set()
            self.ready_event.set()
            self._terminate_recorder()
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
                msg = tr("err_connect_timeout", self.lang)
                emit("ERROR", msg)
                notify_ui("error", msg)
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
    """Fallback provider using the public Gemini Multimodal REST API (generateContent)."""

    def __init__(self, settings: dict, pre: str, post: str, api_key: str) -> None:
        super().__init__(settings, pre, post)
        self.api_key = api_key
        self.model = str(settings.get("gemini_model", "gemini-2.5-flash") or "gemini-2.5-flash").strip()
        self.api_base = str(
            settings.get("gemini_api_base", "https://generativelanguage.googleapis.com")
            or "https://generativelanguage.googleapis.com"
        ).rstrip("/")
        self._pcm_chunks: list[bytes] = []
        self._context_ready = threading.Event()
        self._atspi_txt = ""
        self._phrases = ""

    def start(self) -> None:
        if not self._spawn_recorder():
            self.cancel()
            return
        notify_ui("recording", tr("listening", self.lang))
        threading.Thread(target=self._context_thread, daemon=True).start()
        threading.Thread(target=self._capture_and_transcribe_thread, daemon=True).start()

    def stop(self) -> None:
        if self.stop_event.is_set():
            return
        self.stop_event.set()
        self._terminate_recorder()
        notify_ui("finalizing", tr("processing", self.lang))

    def cancel(self, sync: bool = False) -> None:
        self.cancel_event.set()
        self.stop_event.set()
        self._terminate_recorder()
        notify_ui("idle", "")
        if sync:
            self.done_event.wait(timeout=1.5)
        self.done_event.set()

    def _context_thread(self) -> None:
        try:
            self._atspi_txt, self._phrases = collect_session_context(
                self.settings, self.pre, self.post, f"gemini_api ({self.model})"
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
        if self._atspi_txt:
            parts.append(f"Active window context:\n{self._atspi_txt}")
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
            proc = self.rec_proc
            if proc and proc.stdout:
                while not self.stop_event.is_set() and not self.cancel_event.is_set():
                    data = proc.stdout.read(CHUNK_BYTES)
                    if not data:
                        break
                    self._pcm_chunks.append(data)
            self._terminate_recorder()
            if self.rec_proc:
                try:
                    self.rec_proc.wait(timeout=1.0)
                except Exception:
                    pass

            if self.cancel_event.is_set():
                return

            pcm = b"".join(self._pcm_chunks)
            if len(pcm) < SAMPLE_RATE // 4:  # < 125ms
                emit("FINAL", "")
                notify_ui("idle", "")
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
            emit("FINAL", final_text)
            notify_ui("idle", "")
        except urllib.error.HTTPError as e:
            if not self.cancel_event.is_set():
                err_body = ""
                try:
                    err_body = e.read(256).decode("utf-8", errors="replace")
                except Exception:
                    pass
                log(f"gemini_api HTTP {e.code}: {err_body}")
                msg = format_user_error(f"Gemini API HTTP {e.code}", self.lang)
                emit("ERROR", msg)
                notify_ui("error", msg)
        except Exception as e:
            if not self.cancel_event.is_set():
                log(f"gemini_api error: {e}")
                msg = format_user_error(str(e), self.lang)
                emit("ERROR", msg)
                notify_ui("error", msg)
        finally:
            self._terminate_recorder()
            self.done_event.set()


def create_session(pre: str, post: str) -> BaseVoiceSession | None:
    settings = load_settings()
    lang = resolve_lang(settings)
    provider = str(settings.get("provider", "auto") or "auto").strip().lower()

    if provider in ("auto", "antigravity"):
        addr, token, source = discover_antigravity_daemon()
        if addr and token:
            log(f"selected provider=antigravity via {source}")
            return AntigravityVoiceSession(settings, pre, post, addr, token, source)
        if provider == "antigravity":
            msg = tr("err_no_backend", lang)
            emit("ERROR", msg)
            notify_ui("error", msg)
            return None

    api_key = load_gemini_api_key(settings)
    if api_key:
        log(f"selected provider=gemini_api (model={settings.get('gemini_model', 'gemini-2.5-flash')})")
        return GeminiApiVoiceSession(settings, pre, post, api_key)

    msg = tr("err_no_gemini_key", lang) if provider == "gemini_api" else tr("err_no_backend", lang)
    emit("ERROR", msg)
    notify_ui("error", msg)
    return None


_CURRENT_SESSION: BaseVoiceSession | None = None


def _cleanup_on_exit(*_args) -> None:
    global _CURRENT_SESSION
    s = _CURRENT_SESSION
    if s and not s.done_event.is_set():
        log("cleanup_on_exit: gracefully ending active session")
        s.cancel(sync=True)


def run_cli_test(seconds: float) -> int:
    s = create_session("", "")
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

    log("backend worker v3.0 started")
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
            _CURRENT_SESSION = create_session(pre, post)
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
