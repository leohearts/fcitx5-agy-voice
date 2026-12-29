#!/usr/bin/env python3
"""Cross-platform 16kHz 16-bit mono PCM audio capture (Linux, Windows WinMM, macOS)."""

import ctypes
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import wave

SAMPLE_RATE = 16000
CHUNK_BYTES = 3200  # 100ms of 16kHz 16-bit mono PCM


class AudioCapture:
    """Abstract PCM chunk stream returning 16kHz s16le mono chunks."""

    def start(self) -> None:
        raise NotImplementedError

    def read_chunk(self) -> bytes:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError


class WavFileCapture(AudioCapture):
    """Deterministic WAV playback capture for automated / headless VM testing."""

    def __init__(self, wav_path: str) -> None:
        self._path = wav_path
        self._wf: wave.Wave_read | None = None
        self._stopped = threading.Event()

    def start(self) -> None:
        self._wf = wave.open(self._path, "rb")

    def read_chunk(self) -> bytes:
        if self._stopped.is_set() or self._wf is None:
            return b""
        frames = self._wf.readframes(CHUNK_BYTES // 2)
        time.sleep(0.095)
        if self._stopped.is_set():
            return b""
        if not frames:
            # Keep streaming silence after the clip ends, just like an open microphone,
            # until the user clicks Done / presses Space / cancels.
            return b"\x00" * CHUNK_BYTES
        if len(frames) < CHUNK_BYTES:
            frames += b"\x00" * (CHUNK_BYTES - len(frames))
        return frames

    def stop(self) -> None:
        self._stopped.set()
        if self._wf is not None:
            try:
                self._wf.close()
            except Exception:
                pass
            self._wf = None


class SubprocessCapture(AudioCapture):
    """Subprocess stdout raw PCM capture (Linux parecord, macOS rec/ffmpeg)."""

    def __init__(self, cmd: list[str]) -> None:
        self._cmd = cmd
        self._proc: subprocess.Popen | None = None

    def start(self) -> None:
        self._proc = subprocess.Popen(
            self._cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )

    def read_chunk(self) -> bytes:
        if not self._proc or not self._proc.stdout:
            return b""
        return self._proc.stdout.read(CHUNK_BYTES)

    def stop(self) -> None:
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass


class SoundDeviceCapture(AudioCapture):
    """PortAudio capture via sounddevice (cross-platform optional dependency)."""

    def __init__(self) -> None:
        import sounddevice as sd

        self._sd = sd
        self._q: queue.Queue[bytes] = queue.Queue(maxsize=200)
        self._stream = None
        self._stopped = threading.Event()

    def _cb(self, indata, _frames, _time_info, _status) -> None:
        if not self._stopped.is_set():
            try:
                self._q.put_nowait(bytes(indata))
            except queue.Full:
                pass

    def start(self) -> None:
        self._stream = self._sd.RawInputStream(
            samplerate=SAMPLE_RATE,
            blocksize=CHUNK_BYTES // 2,
            channels=1,
            dtype="int16",
            callback=self._cb,
        )
        self._stream.start()

    def read_chunk(self) -> bytes:
        while not self._stopped.is_set():
            try:
                return self._q.get(timeout=0.15)
            except queue.Empty:
                continue
        return b""

    def stop(self) -> None:
        self._stopped.set()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


class PyAudioCapture(AudioCapture):
    """PyAudio capture fallback (cross-platform optional dependency)."""

    def __init__(self) -> None:
        import pyaudio

        self._pa_mod = pyaudio
        self._pa = None
        self._stream = None
        self._stopped = threading.Event()

    def start(self) -> None:
        self._pa = self._pa_mod.PyAudio()
        self._stream = self._pa.open(
            format=self._pa_mod.paInt16,
            channels=1,
            rate=SAMPLE_RATE,
            input=True,
            frames_per_buffer=CHUNK_BYTES // 2,
        )

    def read_chunk(self) -> bytes:
        if self._stopped.is_set() or self._stream is None:
            return b""
        try:
            return self._stream.read(CHUNK_BYTES // 2, exception_on_overflow=False)
        except Exception:
            return b""

    def stop(self) -> None:
        self._stopped.set()
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None


class WinMMCapture(AudioCapture):
    """Zero-dependency native Windows audio capture via winmm.dll (waveIn*)."""

    WAVE_MAPPER = 0xFFFFFFFF
    WAVE_FORMAT_PCM = 1
    CALLBACK_EVENT = 0x00050000
    WHDR_DONE = 0x00000001

    def __init__(self) -> None:
        self._winmm = ctypes.windll.winmm
        self._k32 = ctypes.windll.kernel32
        self._hwi = ctypes.c_void_p()
        self._event = None
        self._headers = []
        self._buffers = []
        self._stopped = threading.Event()
        self._idx = 0

    def start(self) -> None:
        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [
                ("wFormatTag", ctypes.c_uint16),
                ("nChannels", ctypes.c_uint16),
                ("nSamplesPerSec", ctypes.c_uint32),
                ("nAvgBytesPerSec", ctypes.c_uint32),
                ("nBlockAlign", ctypes.c_uint16),
                ("wBitsPerSample", ctypes.c_uint16),
                ("cbSize", ctypes.c_uint16),
            ]

        class WAVEHDR(ctypes.Structure):
            _fields_ = [
                ("lpData", ctypes.c_void_p),
                ("dwBufferLength", ctypes.c_uint32),
                ("dwBytesRecorded", ctypes.c_uint32),
                ("dwUser", ctypes.c_size_t),
                ("dwFlags", ctypes.c_uint32),
                ("dwLoops", ctypes.c_uint32),
                ("lpNext", ctypes.c_void_p),
                ("reserved", ctypes.c_size_t),
            ]

        self._WAVEHDR = WAVEHDR
        wfx = WAVEFORMATEX(
            wFormatTag=self.WAVE_FORMAT_PCM,
            nChannels=1,
            nSamplesPerSec=SAMPLE_RATE,
            nAvgBytesPerSec=SAMPLE_RATE * 2,
            nBlockAlign=2,
            wBitsPerSample=16,
            cbSize=0,
        )
        self._event = self._k32.CreateEventW(None, False, False, None)
        res = self._winmm.waveInOpen(
            ctypes.byref(self._hwi),
            self.WAVE_MAPPER,
            ctypes.byref(wfx),
            self._event,
            0,
            self.CALLBACK_EVENT,
        )
        if res != 0:
            self._k32.CloseHandle(self._event)
            self._event = None
            raise RuntimeError(f"waveInOpen failed (code={res})")

        for _ in range(4):
            buf = ctypes.create_string_buffer(CHUNK_BYTES)
            hdr = WAVEHDR(
                lpData=ctypes.cast(buf, ctypes.c_void_p),
                dwBufferLength=CHUNK_BYTES,
            )
            self._winmm.waveInPrepareHeader(self._hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self._winmm.waveInAddBuffer(self._hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self._buffers.append(buf)
            self._headers.append(hdr)

        res = self._winmm.waveInStart(self._hwi)
        if res != 0:
            self.stop()
            raise RuntimeError(f"waveInStart failed (code={res})")

    def read_chunk(self) -> bytes:
        while not self._stopped.is_set() and self._hwi.value:
            hdr = self._headers[self._idx]
            if hdr.dwFlags & self.WHDR_DONE:
                n = hdr.dwBytesRecorded
                data = self._buffers[self._idx].raw[:n]
                hdr.dwFlags &= ~self.WHDR_DONE
                hdr.dwBytesRecorded = 0
                self._winmm.waveInAddBuffer(self._hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
                self._idx = (self._idx + 1) % len(self._headers)
                if data:
                    return data
            else:
                self._k32.WaitForSingleObject(self._event, 120)
        return b""

    def stop(self) -> None:
        self._stopped.set()
        if self._event:
            try:
                self._k32.SetEvent(self._event)
            except Exception:
                pass
        if self._hwi.value:
            try:
                self._winmm.waveInStop(self._hwi)
                self._winmm.waveInReset(self._hwi)
                for hdr in self._headers:
                    self._winmm.waveInUnprepareHeader(
                        self._hwi, ctypes.byref(hdr), ctypes.sizeof(hdr)
                    )
                self._winmm.waveInClose(self._hwi)
            except Exception:
                pass
            self._hwi = ctypes.c_void_p()
        if self._event:
            try:
                self._k32.CloseHandle(self._event)
            except Exception:
                pass
            self._event = None
        self._headers.clear()
        self._buffers.clear()


def create_audio_capture() -> AudioCapture:
    """Create the best zero-latency PCM audio capture backend for the current OS."""
    test_wav = os.environ.get("AGY_VOICE_TEST_WAV", "").strip()
    if test_wav and os.path.isfile(test_wav):
        return WavFileCapture(test_wav)

    if sys.platform.startswith("linux") and shutil.which("parecord"):
        return SubprocessCapture(
            [
                "parecord",
                "--raw",
                "--format=s16le",
                f"--rate={SAMPLE_RATE}",
                "--channels=1",
                "--latency-msec=80",
            ]
        )

    if sys.platform == "win32":
        return WinMMCapture()

    # macOS or generic fallback: prefer sounddevice / pyaudio, then sox rec / ffmpeg
    for cls in (SoundDeviceCapture, PyAudioCapture):
        try:
            return cls()
        except Exception:
            continue

    if sys.platform == "darwin":
        if shutil.which("rec"):
            return SubprocessCapture(
                ["rec", "-q", "-t", "raw", "-b", "16", "-e", "signed-integer", "-c", "1", "-r", str(SAMPLE_RATE), "-"]
            )
        if shutil.which("ffmpeg"):
            return SubprocessCapture(
                ["ffmpeg", "-loglevel", "quiet", "-f", "avfoundation", "-i", ":0", "-ar", str(SAMPLE_RATE), "-ac", "1", "-f", "s16le", "-"]
            )

    raise RuntimeError("No supported audio capture backend found (install sounddevice, pyaudio, or parecord/sox)")
