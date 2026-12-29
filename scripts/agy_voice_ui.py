#!/usr/bin/env python3
"""Clean, portable light-themed floating overlay pill and system tray UI for fcitx5-agy-voice."""

import ctypes
import ctypes.util
import glob
import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from atspi_context import ensure_a11y_enabled
from i18n import LISTENING_LABELS, resolve_lang, tr

from PyQt6 import sip
from PyQt6.QtCore import QMargins, QObject, QRect, QSize, QSocketNotifier, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPainterPath, QPixmap, QRegion
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
CTRL_SOCK = RUNTIME_DIR / "fcitx5-agy-voice.sock"
UI_SOCK = RUNTIME_DIR / "fcitx5-agy-voice-ui.sock"
CONFIG_DIR = Path.home() / ".config" / "fcitx5-agy-voice"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
PHRASES_FILE = CONFIG_DIR / "phrases.txt"
CONTEXT_DEBUG_LOG = Path("/tmp/fcitx5-agy-voice/context_debug.log")


def load_shared_lib(soname: str, fallback_name: str):
    """Portably load an optional desktop library; returns None cleanly if unavailable."""
    for candidate in (soname, ctypes.util.find_library(fallback_name)):
        if not candidate:
            continue
        try:
            return ctypes.CDLL(candidate)
        except OSError:
            continue
    return None


class OptionalWaylandEffects:
    """Optional standard Layer-Shell (zwlr_layer_shell_v1) and KWin blur with safe no-op fallback."""

    LAYER_OVERLAY = 3
    KBD_NONE = 0
    ANCHOR_BOTTOM = 2

    def __init__(self) -> None:
        self.ls_lib = None
        self.kw_lib = None
        try:
            lib = load_shared_lib("libLayerShellQtInterface.so.6", "LayerShellQtInterface")
            if lib is not None:
                self._use_ls = lib._ZN12LayerShellQt5Shell13useLayerShellEv
                self._use_ls.restype = None

                self._get = lib._ZN12LayerShellQt6Window3getEP7QWindow
                self._get.argtypes = [ctypes.c_void_p]
                self._get.restype = ctypes.c_void_p

                self._set_layer = lib._ZN12LayerShellQt6Window8setLayerENS0_5LayerE
                self._set_layer.argtypes = [ctypes.c_void_p, ctypes.c_int]

                self._set_kbd = lib._ZN12LayerShellQt6Window24setKeyboardInteractivityENS0_21KeyboardInteractivityE
                self._set_kbd.argtypes = [ctypes.c_void_p, ctypes.c_int]

                self._set_activate = lib._ZN12LayerShellQt6Window17setActivateOnShowEb
                self._set_activate.argtypes = [ctypes.c_void_p, ctypes.c_bool]

                self._set_active_screen = lib._ZN12LayerShellQt6Window26setWantsToBeOnActiveScreenEb
                self._set_active_screen.argtypes = [ctypes.c_void_p, ctypes.c_bool]

                self._set_anchors = lib._ZN12LayerShellQt6Window10setAnchorsE6QFlagsINS0_6AnchorEE
                self._set_anchors.argtypes = [ctypes.c_void_p, ctypes.c_int]

                self._set_ez = lib._ZN12LayerShellQt6Window16setExclusiveZoneEi
                self._set_ez.argtypes = [ctypes.c_void_p, ctypes.c_int]

                self._set_margins = lib._ZN12LayerShellQt6Window10setMarginsERK8QMargins
                self._set_margins.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

                self._set_desired_size = lib._ZN12LayerShellQt6Window14setDesiredSizeERK5QSize
                self._set_desired_size.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

                self.ls_lib = lib
        except Exception:
            self.ls_lib = None

        try:
            kw = load_shared_lib("libKF6WindowSystem.so.6", "KF6WindowSystem")
            if kw is not None:
                self._blur = kw._ZN14KWindowEffects16enableBlurBehindEP7QWindowbRK7QRegion
                self._blur.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_void_p]
                self.kw_lib = kw
        except Exception:
            self.kw_lib = None

    def enable_before_app(self) -> None:
        if self.ls_lib is not None:
            self._use_ls()

    def configure_bottom(self, widget: QWidget, margin_bottom: int = 18) -> int | None:
        if self.ls_lib is None:
            return None
        widget.winId()
        wh = widget.windowHandle()
        if wh is None:
            return None
        lsw = self._get(sip.unwrapinstance(wh))
        if not lsw:
            return None
        self._set_layer(lsw, self.LAYER_OVERLAY)
        self._set_kbd(lsw, self.KBD_NONE)
        self._set_activate(lsw, False)
        self._set_active_screen(lsw, True)
        self._set_anchors(lsw, self.ANCHOR_BOTTOM)
        self._set_ez(lsw, 0)
        margins = QMargins(0, 0, 0, margin_bottom)
        self._set_margins(lsw, sip.unwrapinstance(margins))
        return lsw

    def update_size(self, widget: QWidget, lsw: int | None, size: QSize, margin_bottom: int = 18) -> None:
        if self.ls_lib is not None and lsw:
            self._set_desired_size(lsw, sip.unwrapinstance(size))
        else:
            # Portable non-LayerShell fallback (X11 / other desktops): bottom-center positioning.
            scr = QApplication.primaryScreen()
            if scr is not None:
                geo = scr.availableGeometry()
                widget.move(
                    geo.x() + (geo.width() - size.width()) // 2,
                    geo.y() + geo.height() - size.height() - margin_bottom,
                )

    def set_blur(self, widget: QWidget, enabled: bool, card_rect: QRect, radius: int) -> None:
        if self.kw_lib is None:
            return
        wh = widget.windowHandle()
        if wh is None:
            return
        if enabled:
            path = QPainterPath()
            path.addRoundedRect(
                float(card_rect.x()),
                float(card_rect.y()),
                float(card_rect.width()),
                float(card_rect.height()),
                float(radius),
                float(radius),
            )
            region = QRegion(path.toFillPolygon().toPolygon())
        else:
            region = QRegion()
        self._blur(sip.unwrapinstance(wh), enabled, sip.unwrapinstance(region))


WAYLAND_FX = OptionalWaylandEffects()


def send_ctrl(cmd: str) -> str:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(1.5)
            s.connect(str(CTRL_SOCK))
            s.sendall((cmd + "\n").encode("utf-8"))
            return s.recv(128).decode("utf-8", errors="replace").strip()
    except OSError:
        return "ERR"


def send_ctrl_async(cmd: str) -> None:
    threading.Thread(target=send_ctrl, args=(cmd,), daemon=True).start()


def load_settings() -> dict:
    defaults = {
        "hotkey": "Control+Alt+M",
        "language": "auto",
        "provider": "auto",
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
    if SETTINGS_FILE.is_file():
        try:
            defaults.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    return defaults


def save_settings(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    send_ctrl_async("RELOAD")


def has_wayland_caret_overlay() -> bool:
    return send_ctrl("OVERLAY") in ("WAYLAND_CARET", "WAYLAND_LAYER")


class EvdevMouseMonitor(QObject):
    """Read-only Linux evdev mouse button monitor (no EVIOCGRAB, portable across Wayland/X11)."""

    button_pressed = pyqtSignal(int)

    EV_KEY = 0x01
    BTN_MIDDLE = 274
    BTN_SIDE = 275
    BTN_EXTRA = 276
    EVENT_FMT = "llHHI"
    EVENT_SIZE = struct.calcsize(EVENT_FMT)

    def __init__(self) -> None:
        super().__init__()
        self._stop = threading.Event()
        self._mode = "off"
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def set_mode(self, mode: str) -> None:
        self._mode = mode

    def stop(self) -> None:
        self._stop.set()

    def _discover_devices(self) -> dict[int, str]:
        fds: dict[int, str] = {}
        for cap_path in sorted(glob.glob("/sys/class/input/event*/device/capabilities/key")):
            ev = cap_path.split("/")[4]
            dev_path = f"/dev/input/{ev}"
            if not os.access(dev_path, os.R_OK):
                continue
            try:
                bits = 0
                for part in Path(cap_path).read_text().strip().split():
                    bits = (bits << 64) | int(part, 16)
                wanted = (
                    ((bits >> self.BTN_MIDDLE) & 1)
                    or ((bits >> self.BTN_SIDE) & 1)
                    or ((bits >> self.BTN_EXTRA) & 1)
                )
                if not wanted:
                    continue
                fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)
                fds[fd] = dev_path
            except OSError:
                continue
        return fds

    def _run(self) -> None:
        fds: dict[int, str] = {}
        last_scan = 0.0
        try:
            while not self._stop.is_set():
                if self._mode == "off":
                    if fds:
                        for fd in list(fds):
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                        fds.clear()
                    self._stop.wait(0.4)
                    continue

                now = time.monotonic()
                if not fds or (now - last_scan > 15.0):
                    new_paths = set(fds.values())
                    if not fds:
                        fds = self._discover_devices()
                    else:
                        # Check for hotplugged mice
                        for cap_path in sorted(
                            glob.glob("/sys/class/input/event*/device/capabilities/key")
                        ):
                            ev = cap_path.split("/")[4]
                            dev_path = f"/dev/input/{ev}"
                            if dev_path in new_paths or not os.access(dev_path, os.R_OK):
                                continue
                            try:
                                bits = 0
                                for part in Path(cap_path).read_text().strip().split():
                                    bits = (bits << 64) | int(part, 16)
                                if (
                                    ((bits >> self.BTN_MIDDLE) & 1)
                                    or ((bits >> self.BTN_SIDE) & 1)
                                    or ((bits >> self.BTN_EXTRA) & 1)
                                ):
                                    fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)
                                    fds[fd] = dev_path
                            except OSError:
                                continue
                    last_scan = now

                if not fds:
                    self._stop.wait(2.0)
                    continue

                try:
                    ready, _, _ = select.select(list(fds.keys()), [], [], 0.35)
                except (OSError, ValueError):
                    for fd in list(fds):
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                    fds.clear()
                    continue

                for fd in ready:
                    try:
                        chunk = os.read(fd, self.EVENT_SIZE * 16)
                        if not chunk:
                            raise OSError("EOF")
                    except BlockingIOError:
                        continue
                    except OSError:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                        fds.pop(fd, None)
                        continue

                    offset = 0
                    while offset + self.EVENT_SIZE <= len(chunk):
                        _, _, ev_type, code, value = struct.unpack_from(
                            self.EVENT_FMT, chunk, offset
                        )
                        offset += self.EVENT_SIZE
                        if ev_type == self.EV_KEY and value == 1 and code in (
                            self.BTN_MIDDLE,
                            self.BTN_SIDE,
                            self.BTN_EXTRA,
                        ):
                            self.button_pressed.emit(code)
        finally:
            for fd in list(fds):
                try:
                    os.close(fd)
                except OSError:
                    pass


def open_path_clean(path: Path) -> None:
    """Open a file with the user's default app without leaking layer-shell Qt env vars."""
    env = os.environ.copy()
    env.pop("QT_WAYLAND_SHELL_INTEGRATION", None)
    subprocess.Popen(["xdg-open", str(path)], env=env, start_new_session=True)


def make_tray_icon(recording: bool = False) -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    bg = QColor("#EF4444") if recording else QColor("#2563EB")
    p.setBrush(bg)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(6, 6, 52, 52)
    p.setBrush(QColor("#FFFFFF"))
    p.drawRoundedRect(25, 16, 14, 22, 7, 7)
    p.drawRect(30, 38, 4, 8)
    p.drawRoundedRect(22, 45, 20, 4, 2, 2)
    p.end()
    return QIcon(pix)


class MiniIndicator(QWidget):
    """Tiny, low-opacity, 100% click-through pill shown while finalizing in the background."""

    def __init__(self, lang: str = "en") -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self._lang = lang
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setWindowOpacity(0.56)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)

        self.card = QFrame()
        self.card.setObjectName("miniCard")
        self.card.setStyleSheet(
            """
            #miniCard {
                background-color: rgba(255, 255, 255, 224);
                border: 1px solid rgba(148, 163, 184, 110);
                border-radius: 13px;
            }
            QLabel#miniDot {
                background-color: #3B82F6;
                border-radius: 3px;
            }
            QLabel#miniText {
                color: #334155;
                font-size: 11px;
                font-weight: 500;
            }
            """
        )

        row = QHBoxLayout(self.card)
        row.setContentsMargins(10, 4, 11, 4)
        row.setSpacing(6)

        self.dot = QLabel()
        self.dot.setObjectName("miniDot")
        self.dot.setFixedSize(6, 6)
        row.addWidget(self.dot)

        self.label = QLabel(tr("processing", self._lang))
        self.label.setObjectName("miniText")
        row.addWidget(self.label)

        outer.addWidget(self.card)
        self.setFixedSize(98, 30)
        self._lsw = WAYLAND_FX.configure_bottom(self, margin_bottom=20)
        self.setMask(QRegion())

        self._pulse_on = True
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(360)
        self._pulse_timer.timeout.connect(self._tick_pulse)
        self._auto_hide = QTimer(self)
        self._auto_hide.setSingleShot(True)
        self._auto_hide.timeout.connect(self.dismiss)
        self.hide()

    def _tick_pulse(self) -> None:
        self._pulse_on = not self._pulse_on
        color = "#3B82F6" if self._pulse_on else "#BFDBFE"
        self.dot.setStyleSheet(f"background-color: {color}; border-radius: 3px;")

    def show_mini(self, text: str = "", auto_hide_ms: int = 0, blur: bool = True) -> None:
        self._auto_hide.stop()
        self.label.setText(text or tr("processing", self._lang))
        self.layout().activate()
        sz = QSize(max(92, self.sizeHint().width()), 30)
        self.setFixedSize(sz)
        WAYLAND_FX.update_size(self, self._lsw, sz, margin_bottom=20)
        WAYLAND_FX.set_blur(self, blur, QRect(4, 4, sz.width() - 8, sz.height() - 8), 13)
        self.setMask(QRegion())
        if not self.isVisible():
            self.show()
        self._pulse_timer.start()
        if auto_hide_ms > 0:
            self._auto_hide.start(auto_hide_ms)

    def dismiss(self) -> None:
        self._auto_hide.stop()
        self._pulse_timer.stop()
        if self.isVisible():
            self.hide()


class RecordingPill(QWidget):
    """Frosted-glass, clickable, non-focus-stealing light floating card."""

    MIN_WIDTH = 280
    MAX_WIDTH = 560
    MAX_TEXT_HEIGHT = 152

    def __init__(self, on_done, on_cancel, lang: str = "en") -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self._lang = lang
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        self.card = QFrame()
        self.card.setObjectName("card")

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(13, 8, 11, 9)
        card_layout.setSpacing(4)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)

        self.dot = QLabel()
        self.dot.setObjectName("dot")
        self.dot.setFixedSize(6, 6)
        header.addWidget(self.dot)

        self.meta_label = QLabel(tr("listening", self._lang))
        self.meta_label.setObjectName("metaLabel")
        header.addWidget(self.meta_label)

        header.addStretch(1)

        self.done_btn = QPushButton(tr("done", self._lang))
        self.done_btn.setObjectName("doneBtn")
        self.done_btn.setFixedHeight(24)
        self.done_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.done_btn.clicked.connect(on_done)
        header.addWidget(self.done_btn)

        self.cancel_btn = QPushButton(tr("cancel", self._lang))
        self.cancel_btn.setObjectName("cancelBtn")
        self.cancel_btn.setFixedHeight(24)
        self.cancel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cancel_btn.clicked.connect(on_cancel)
        header.addWidget(self.cancel_btn)

        card_layout.addLayout(header)

        self.transcript = QTextEdit()
        self.transcript.setObjectName("transcript")
        self.transcript.setReadOnly(True)
        self.transcript.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.transcript.setFrameShape(QFrame.Shape.NoFrame)
        self.transcript.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.transcript.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.transcript.document().setDocumentMargin(1)
        self.transcript.hide()
        card_layout.addWidget(self.transcript)

        outer.addWidget(self.card)
        self._lsw = WAYLAND_FX.configure_bottom(self, margin_bottom=18)
        self._font_px = 0
        self._opacity = 0.90
        self._blur = True
        self.apply_appearance(0.90, True)
        self.reset_compact()
        self.hide()

    def apply_appearance(self, opacity: float, blur: bool) -> None:
        self._opacity = max(0.35, min(1.0, float(opacity)))
        self._blur = bool(blur)
        eff_alpha = min(0.82, max(0.34, self._opacity * 0.80)) if self._blur else self._opacity
        bg_alpha = int(round(eff_alpha * 255))
        self.card.setStyleSheet(
            f"""
            #card {{
                background-color: rgba(255, 255, 255, {bg_alpha});
                border: 1px solid rgba(148, 163, 184, 105);
                border-radius: 16px;
            }}
            QLabel#dot {{
                background-color: rgba(239, 68, 68, 175);
                border-radius: 3px;
            }}
            QLabel#metaLabel {{
                color: #94A3B8;
                font-size: 11px;
                font-weight: 500;
            }}
            QTextEdit#transcript {{
                background: transparent;
                border: none;
                color: #0F172A;
                padding: 0px;
                selection-background-color: rgba(59, 130, 246, 55);
            }}
            QScrollBar:vertical {{
                width: 4px;
                background: transparent;
                margin: 2px 0px;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(148, 163, 184, 130);
                border-radius: 2px;
                min-height: 16px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QPushButton#doneBtn {{
                background-color: rgba(37, 99, 235, 34);
                color: #1D4ED8;
                border: 1px solid rgba(37, 99, 235, 58);
                border-radius: 12px;
                padding: 0px 12px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton#doneBtn:hover {{
                background-color: rgba(37, 99, 235, 58);
            }}
            QPushButton#cancelBtn {{
                background-color: rgba(15, 23, 42, 14);
                color: #64748B;
                border: 1px solid rgba(148, 163, 184, 65);
                border-radius: 12px;
                padding: 0px 10px;
                font-size: 11px;
                font-weight: 500;
            }}
            QPushButton#cancelBtn:hover {{
                background-color: rgba(15, 23, 42, 28);
                color: #334155;
            }}
            """
        )
        if self.isVisible():
            WAYLAND_FX.set_blur(
                self, self._blur, QRect(6, 6, self.width() - 12, self.height() - 12), 16
            )

    def _apply_font_size(self, text_len: int) -> None:
        if text_len <= 50:
            px = 17
        elif text_len <= 130:
            px = 15
        else:
            px = 14
        if px != self._font_px:
            self._font_px = px
            f = self.transcript.font()
            f.setPixelSize(px)
            self.transcript.setFont(f)

    def _fit_to_content(self, has_text: bool) -> None:
        if not has_text:
            self.transcript.hide()
            sz = QSize(self.MIN_WIDTH, 54)
        else:
            text_len = len(self.transcript.toPlainText())
            self._apply_font_size(text_len)
            target_w = self.MIN_WIDTH if text_len < 12 else (
                420 if text_len < 34 else self.MAX_WIDTH
            )
            inner_w = target_w - 38
            self.transcript.setFixedWidth(inner_w)
            self.transcript.document().setTextWidth(inner_w - 6)
            doc_h = int(self.transcript.document().size().height()) + 6
            text_h = max(28, min(doc_h, self.MAX_TEXT_HEIGHT))
            self.transcript.setFixedHeight(text_h)
            if not self.transcript.isVisible():
                self.transcript.show()
            sb = self.transcript.verticalScrollBar()
            if sb:
                sb.setValue(sb.maximum())
            sz = QSize(target_w, 54 + text_h + 4)

        self.layout().activate()
        sz = QSize(max(sz.width(), self.sizeHint().width() + 8), sz.height())
        self.setFixedSize(sz)
        WAYLAND_FX.update_size(self, self._lsw, sz, margin_bottom=18)
        WAYLAND_FX.set_blur(self, self._blur, QRect(6, 6, sz.width() - 12, sz.height() - 12), 16)

    def show_dock_only(self) -> None:
        """Compact clickable [Done / Cancel] dock when the Wayland caret bubble shows text."""
        self.meta_label.setText("语音")
        self.transcript.clear()
        self.transcript.hide()
        sz = QSize(184, 50)
        self.layout().activate()
        sz = QSize(max(sz.width(), self.sizeHint().width() + 8), sz.height())
        self.setFixedSize(sz)
        WAYLAND_FX.update_size(self, self._lsw, sz, margin_bottom=18)
        WAYLAND_FX.set_blur(self, self._blur, QRect(6, 6, sz.width() - 12, sz.height() - 12), 16)
        if not self.isVisible():
            self.show()

    def reset_compact(self) -> None:
        self.meta_label.setText(tr("listening", self._lang))
        self.transcript.clear()
        self._font_px = 0
        self._apply_font_size(0)
        self._fit_to_content(has_text=False)

    def show_message(self, text: str) -> None:
        clean = text.strip()
        if not clean or clean in LISTENING_LABELS:
            self.reset_compact()
        else:
            self.meta_label.setText(tr("chars_fmt", self._lang, n=len(clean)))
            self.transcript.setPlainText(clean)
            self._fit_to_content(has_text=True)
        if not self.isVisible():
            self.show()

    def hide_and_reset(self) -> None:
        if self.isVisible():
            self.hide()
        self.reset_compact()


class VoiceTrayApp:
    def __init__(self, app: QApplication) -> None:
        self.app = app
        self._state = "idle"
        self._caret_overlay_active = False

        cfg = load_settings()
        self.lang = resolve_lang(cfg)
        self.mini = MiniIndicator(lang=self.lang)
        self.mini._auto_hide.timeout.connect(self._on_mini_timeout)
        self.pill = RecordingPill(
            on_done=self._on_click_done, on_cancel=self._on_click_cancel, lang=self.lang
        )
        self.pill.apply_appearance(
            float(cfg.get("overlay_opacity", 0.92)), bool(cfg.get("overlay_blur", False))
        )

        self.mouse_monitor = EvdevMouseMonitor()
        self.mouse_monitor.set_mode(str(cfg.get("mouse_control_mode", "off")))
        self.mouse_monitor.button_pressed.connect(self._on_evdev_mouse_button)

        self.icon_idle = make_tray_icon(False)
        self.icon_rec = make_tray_icon(True)

        self.tray = QSystemTrayIcon(self.icon_idle)
        self.tray.setToolTip(tr("tray_tooltip", self.lang))
        self.tray.activated.connect(self._on_tray_activated)

        menu = QMenu()
        act_toggle = QAction(tr("menu_toggle", self.lang), menu)
        act_toggle.triggered.connect(lambda: send_ctrl_async("TOGGLE"))
        menu.addAction(act_toggle)

        menu.addSeparator()

        self.act_blur = QAction(tr("menu_blur", self.lang), menu)
        self.act_blur.setCheckable(True)
        self.act_blur.setChecked(bool(cfg.get("overlay_blur", False)))
        self.act_blur.triggered.connect(self._toggle_blur)
        menu.addAction(self.act_blur)

        opacity_menu = QMenu(tr("menu_opacity", self.lang), menu)
        op_group = QActionGroup(opacity_menu)
        op_group.setExclusive(True)
        cur_op = round(float(cfg.get("overlay_opacity", 0.92)), 2)
        for label_key, val in [
            ("op_50", 0.50),
            ("op_62", 0.62),
            ("op_75", 0.75),
            ("op_88", 0.88),
            ("op_95", 0.95),
        ]:
            act = QAction(tr(label_key, self.lang), opacity_menu)
            act.setCheckable(True)
            act.setChecked(abs(cur_op - val) < 0.03)
            act.triggered.connect(lambda checked, v=val: checked and self._set_opacity(v))
            op_group.addAction(act)
            opacity_menu.addAction(act)
        menu.addMenu(opacity_menu)

        self.act_pill = QAction(tr("menu_show_ui", self.lang), menu)
        self.act_pill.setCheckable(True)
        self.act_pill.setChecked(bool(cfg.get("show_floating_ui", True)))
        self.act_pill.triggered.connect(self._toggle_pill)
        menu.addAction(self.act_pill)

        mouse_menu = QMenu(tr("menu_mouse", self.lang), menu)
        mouse_group = QActionGroup(mouse_menu)
        mouse_group.setExclusive(True)
        cur_mouse = str(cfg.get("mouse_control_mode", "off"))
        for label_key, mode_val in [
            ("mouse_off", "off"),
            ("mouse_side", "side_buttons"),
            ("mouse_middle", "middle_button"),
        ]:
            act = QAction(tr(label_key, self.lang), mouse_menu)
            act.setCheckable(True)
            act.setChecked(cur_mouse == mode_val)
            act.triggered.connect(lambda checked, m=mode_val: checked and self._set_mouse_mode(m))
            mouse_group.addAction(act)
            mouse_menu.addAction(act)
        menu.addMenu(mouse_menu)

        provider_menu = QMenu(tr("menu_provider", self.lang), menu)
        prov_group = QActionGroup(provider_menu)
        prov_group.setExclusive(True)
        cur_prov = str(cfg.get("provider", "auto"))
        for label_key, prov_val in [
            ("prov_auto", "auto"),
            ("prov_agy", "antigravity"),
            ("prov_gemini", "gemini_api"),
        ]:
            act = QAction(tr(label_key, self.lang), provider_menu)
            act.setCheckable(True)
            act.setChecked(cur_prov == prov_val)
            act.triggered.connect(lambda checked, p=prov_val: checked and self._set_provider(p))
            prov_group.addAction(act)
            provider_menu.addAction(act)
        menu.addMenu(provider_menu)

        menu.addSeparator()

        self.act_silence = QAction(tr("menu_silence", self.lang), menu)
        self.act_silence.setCheckable(True)
        self.act_silence.setChecked(bool(cfg.get("auto_stop_silence", False)))
        self.act_silence.triggered.connect(self._toggle_silence)
        menu.addAction(self.act_silence)

        self.act_atspi = QAction(tr("menu_atspi", self.lang), menu)
        self.act_atspi.setCheckable(True)
        self.act_atspi.setChecked(bool(cfg.get("context_atspi", True)))
        self.act_atspi.triggered.connect(self._toggle_atspi)
        menu.addAction(self.act_atspi)

        self.act_debug = QAction(tr("menu_debug", self.lang), menu)
        self.act_debug.setCheckable(True)
        self.act_debug.setChecked(bool(cfg.get("debug_context", False)))
        self.act_debug.triggered.connect(self._toggle_debug)
        menu.addAction(self.act_debug)

        menu.addSeparator()

        act_open_settings = QAction(tr("menu_open_settings", self.lang), menu)
        act_open_settings.triggered.connect(self._open_settings_dialog)
        menu.addAction(act_open_settings)

        act_phrases = QAction(tr("menu_phrases", self.lang), menu)
        act_phrases.triggered.connect(self._open_phrases)
        menu.addAction(act_phrases)

        act_settings = QAction(tr("menu_settings", self.lang), menu)
        act_settings.triggered.connect(self._open_settings)
        menu.addAction(act_settings)

        act_debug_log = QAction(tr("menu_debug_log", self.lang), menu)
        act_debug_log.triggered.connect(self._open_debug_log)
        menu.addAction(act_debug_log)

        menu.addSeparator()

        act_quit = QAction(tr("menu_quit", self.lang), menu)
        act_quit.triggered.connect(self.app.quit)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.show()

        self._setup_ui_socket()
        if bool(cfg.get("context_atspi", True)):
            threading.Thread(target=ensure_a11y_enabled, daemon=True).start()

    def _on_evdev_mouse_button(self, code: int) -> None:
        cfg = load_settings()
        mode = str(cfg.get("mouse_control_mode", "off"))
        if mode == "side_buttons":
            if code == EvdevMouseMonitor.BTN_EXTRA:
                if self._state == "recording":
                    self._on_click_done()
                elif self._state == "idle":
                    send_ctrl_async("START")
            elif code == EvdevMouseMonitor.BTN_SIDE:
                if self._state == "recording":
                    self._on_click_cancel()
        elif mode == "middle_button":
            if code == EvdevMouseMonitor.BTN_MIDDLE:
                if self._state == "recording":
                    self._on_click_done()
                elif self._state == "idle":
                    send_ctrl_async("START")

    def _set_mouse_mode(self, mode: str) -> None:
        cfg = load_settings()
        cfg["mouse_control_mode"] = mode
        save_settings(cfg)
        self.mouse_monitor.set_mode(mode)

    def _set_provider(self, provider: str) -> None:
        cfg = load_settings()
        cfg["provider"] = provider
        save_settings(cfg)

    def _on_mini_timeout(self) -> None:
        if self._state in ("finalizing", "cancelling"):
            self._state = "idle"
            self.tray.setIcon(self.icon_idle)

    def _can_show_qt_overlay(self, cfg: dict) -> bool:
        if not cfg.get("show_floating_ui", True) or self._caret_overlay_active:
            return False
        # On Wayland without input_panel_v1 / wlr_layer_shell_v1 (e.g. GNOME Mutter),
        # an xdg_toplevel window steals keyboard focus from the target input field.
        if self.app.platformName() == "wayland":
            return False
        return True

    def _on_click_done(self) -> None:
        cfg = load_settings()
        self._state = "finalizing"
        self.pill.hide_and_reset()
        if self._can_show_qt_overlay(cfg):
            self.mini.show_mini(
                tr("processing", self.lang),
                auto_hide_ms=6500,
                blur=bool(cfg.get("overlay_blur", False)),
            )
        send_ctrl_async("STOP")

    def _on_click_cancel(self) -> None:
        cfg = load_settings()
        self._state = "cancelling"
        self.tray.setIcon(self.icon_idle)
        self.pill.hide_and_reset()
        if self._can_show_qt_overlay(cfg):
            self.mini.show_mini(
                tr("cancelled", self.lang),
                auto_hide_ms=320,
                blur=bool(cfg.get("overlay_blur", False)),
            )
        send_ctrl_async("CANCEL")

    def _setup_ui_socket(self) -> None:
        if UI_SOCK.exists():
            UI_SOCK.unlink()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(str(UI_SOCK))
        os.chmod(UI_SOCK, 0o600)
        self.sock.setblocking(False)
        self.notifier = QSocketNotifier(self.sock.fileno(), QSocketNotifier.Type.Read)
        self.notifier.activated.connect(self._on_ui_event)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.MiddleClick,
        ):
            if self._state == "recording":
                self._on_click_done()
            else:
                send_ctrl_async("TOGGLE")

    def _toggle_blur(self, checked: bool) -> None:
        cfg = load_settings()
        cfg["overlay_blur"] = checked
        save_settings(cfg)
        self.pill.apply_appearance(float(cfg.get("overlay_opacity", 0.90)), checked)

    def _set_opacity(self, value: float) -> None:
        cfg = load_settings()
        cfg["overlay_opacity"] = value
        save_settings(cfg)
        self.pill.apply_appearance(value, bool(cfg.get("overlay_blur", True)))

    def _toggle_silence(self, checked: bool) -> None:
        cfg = load_settings()
        cfg["auto_stop_silence"] = checked
        save_settings(cfg)

    def _toggle_atspi(self, checked: bool) -> None:
        cfg = load_settings()
        cfg["context_atspi"] = checked
        save_settings(cfg)
        if checked:
            threading.Thread(target=ensure_a11y_enabled, daemon=True).start()

    def _toggle_debug(self, checked: bool) -> None:
        cfg = load_settings()
        cfg["debug_context"] = checked
        save_settings(cfg)

    def _toggle_pill(self, checked: bool) -> None:
        cfg = load_settings()
        cfg["show_floating_ui"] = checked
        save_settings(cfg)
        if not checked:
            self.pill.hide_and_reset()
            self.mini.dismiss()

    def _open_settings_dialog(self) -> None:
        env = os.environ.copy()
        env.pop("QT_WAYLAND_SHELL_INTEGRATION", None)
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--settings"],
            env=env,
            start_new_session=True,
        )

    def _open_phrases(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if not PHRASES_FILE.exists():
            PHRASES_FILE.write_text("# One custom term per line\nfcitx5\nZrythm\nKWin\n", encoding="utf-8")
        open_path_clean(PHRASES_FILE)

    def _open_settings(self) -> None:
        load_settings()
        open_path_clean(SETTINGS_FILE)

    def _open_debug_log(self) -> None:
        CONTEXT_DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        if not CONTEXT_DEBUG_LOG.exists():
            CONTEXT_DEBUG_LOG.write_text("# Context debug log (also mirrored to journalctl --user -t agy-voice-context)\n", encoding="utf-8")
        open_path_clean(CONTEXT_DEBUG_LOG)

    def _on_ui_event(self) -> None:
        while True:
            try:
                data = self.sock.recv(65536)
            except BlockingIOError:
                break
            except OSError:
                break
            try:
                msg = json.loads(data.decode("utf-8", errors="replace"))
            except Exception:
                continue

            kind = msg.get("type", "")
            text = msg.get("text", "")
            cfg = load_settings()
            show_ui = bool(cfg.get("show_floating_ui", True))
            blur = bool(cfg.get("overlay_blur", True))
            opacity = float(cfg.get("overlay_opacity", 0.90))

            if kind == "recording":
                self._state = "recording"
                self._caret_overlay_active = has_wayland_caret_overlay()
                self.mini.dismiss()
                self.tray.setIcon(self.icon_rec)
                if self._can_show_qt_overlay(cfg):
                    self.pill.apply_appearance(opacity, blur)
                    self.pill.reset_compact()
                    self.pill.show_message(text or tr("listening", self.lang))
                else:
                    self.pill.hide_and_reset()
            elif kind == "partial":
                if self._state != "recording":
                    continue
                self.tray.setIcon(self.icon_rec)
                if self._can_show_qt_overlay(cfg):
                    self.pill.show_message(text)
            elif kind == "finalizing":
                if self._state == "cancelling":
                    continue
                self._state = "finalizing"
                self.pill.hide_and_reset()
                if self._can_show_qt_overlay(cfg):
                    self.mini.show_mini(
                        tr("processing", self.lang), auto_hide_ms=6500, blur=blur
                    )
            elif kind == "error":
                self._state = "idle"
                self.tray.setIcon(self.icon_idle)
                self.pill.hide_and_reset()
                if self._can_show_qt_overlay(cfg):
                    self.mini.show_mini(
                        text or tr("error", self.lang), auto_hide_ms=2600, blur=blur
                    )
            elif kind == "idle":
                self._state = "idle"
                self.tray.setIcon(self.icon_idle)
                self.pill.hide_and_reset()
                self.mini.dismiss()

    def cleanup(self) -> None:
        self.mouse_monitor.stop()
        try:
            self.sock.close()
        except Exception:
            pass
        if UI_SOCK.exists():
            try:
                UI_SOCK.unlink()
            except OSError:
                pass


class SettingsDialog(QDialog):
    """Standalone light-themed settings window for trayless desktops (e.g. stock GNOME)."""

    def __init__(self) -> None:
        super().__init__()
        self._cfg = load_settings()
        self.lang = resolve_lang(self._cfg)
        self.setWindowTitle(tr("settings_title", self.lang))
        self.setWindowIcon(make_tray_icon(False))
        self.setMinimumWidth(430)
        self.setStyleSheet(
            """
            QDialog { background-color: #ffffff; color: #0f172a; }
            QLabel { color: #1e293b; font-size: 13px; }
            QLineEdit, QComboBox {
                background-color: #f8fafc; color: #0f172a;
                border: 1px solid #cbd5e1; border-radius: 7px;
                padding: 5px 9px; font-size: 13px;
            }
            QCheckBox { color: #0f172a; font-size: 13px; spacing: 8px; }
            QPushButton {
                background-color: #f1f5f9; color: #1e293b;
                border: 1px solid #cbd5e1; border-radius: 8px;
                padding: 6px 12px; font-size: 12px; font-weight: 500;
            }
            QPushButton:hover { background-color: #e2e8f0; }
            QPushButton#primaryBtn {
                background-color: #2563eb; color: #ffffff; border: none; font-weight: 600;
            }
            QPushButton#primaryBtn:hover { background-color: #1d4ed8; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(10)

        self.prov_combo = QComboBox()
        for key, val in [("prov_auto", "auto"), ("prov_agy", "antigravity"), ("prov_gemini", "gemini_api")]:
            self.prov_combo.addItem(tr(key, self.lang), val)
        self.prov_combo.setCurrentIndex(max(0, self.prov_combo.findData(str(self._cfg.get("provider", "auto")))))
        self.prov_combo.currentIndexChanged.connect(lambda _: self._save("provider", self.prov_combo.currentData()))
        form.addRow(tr("menu_provider", self.lang), self.prov_combo)

        self.hotkey_edit = QLineEdit(str(self._cfg.get("hotkey", "Control+Alt+M")))
        self.hotkey_edit.editingFinished.connect(self._on_hotkey_edited)
        form.addRow(tr("settings_hotkey", self.lang), self.hotkey_edit)

        self.op_combo = QComboBox()
        cur_op = float(self._cfg.get("overlay_opacity", 0.92))
        op_items = [("op_50", 0.50), ("op_62", 0.62), ("op_75", 0.75), ("op_88", 0.88), ("op_95", 0.95)]
        best_idx = min(range(len(op_items)), key=lambda i: abs(op_items[i][1] - cur_op))
        for key, val in op_items:
            self.op_combo.addItem(tr(key, self.lang), val)
        self.op_combo.setCurrentIndex(best_idx)
        self.op_combo.currentIndexChanged.connect(lambda _: self._save("overlay_opacity", float(self.op_combo.currentData())))
        form.addRow(tr("menu_opacity", self.lang), self.op_combo)

        self.mouse_combo = QComboBox()
        for key, val in [("mouse_off", "off"), ("mouse_side", "side_buttons"), ("mouse_middle", "middle_button")]:
            self.mouse_combo.addItem(tr(key, self.lang), val)
        self.mouse_combo.setCurrentIndex(max(0, self.mouse_combo.findData(str(self._cfg.get("mouse_control_mode", "off")))))
        self.mouse_combo.currentIndexChanged.connect(lambda _: self._save("mouse_control_mode", self.mouse_combo.currentData()))
        form.addRow(tr("menu_mouse", self.lang), self.mouse_combo)

        root.addLayout(form)

        for key, cfg_key, default in [
            ("menu_show_ui", "show_floating_ui", True),
            ("menu_blur", "overlay_blur", False),
            ("menu_silence", "auto_stop_silence", False),
            ("menu_atspi", "context_atspi", True),
            ("menu_debug", "debug_context", False),
        ]:
            cb = QCheckBox(tr(key, self.lang))
            cb.setChecked(bool(self._cfg.get(cfg_key, default)))
            cb.toggled.connect(lambda checked, ck=cfg_key: self._on_check(ck, checked))
            root.addWidget(cb)

        actions = QHBoxLayout()
        btn_toggle = QPushButton(tr("menu_toggle", self.lang))
        btn_toggle.setObjectName("primaryBtn")
        btn_toggle.clicked.connect(lambda: send_ctrl_async("TOGGLE"))
        actions.addWidget(btn_toggle)

        btn_phrases = QPushButton(tr("menu_phrases", self.lang))
        btn_phrases.clicked.connect(self._open_phrases)
        actions.addWidget(btn_phrases)
        root.addLayout(actions)

        footer = QHBoxLayout()
        btn_json = QPushButton(tr("menu_settings", self.lang))
        btn_json.clicked.connect(lambda: (load_settings(), open_path_clean(SETTINGS_FILE)))
        footer.addWidget(btn_json)

        btn_log = QPushButton(tr("menu_debug_log", self.lang))
        btn_log.clicked.connect(self._open_debug_log)
        footer.addWidget(btn_log)

        footer.addStretch(1)
        btn_close = QPushButton(tr("settings_close", self.lang))
        btn_close.clicked.connect(self.close)
        footer.addWidget(btn_close)
        root.addLayout(footer)

    def _save(self, key: str, value) -> None:
        cfg = load_settings()
        cfg[key] = value
        save_settings(cfg)

    def _on_hotkey_edited(self) -> None:
        hk = self.hotkey_edit.text().strip()
        if hk:
            self._save("hotkey", hk)

    def _on_check(self, key: str, checked: bool) -> None:
        self._save(key, checked)
        if key == "context_atspi" and checked:
            threading.Thread(target=ensure_a11y_enabled, daemon=True).start()

    def _open_phrases(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if not PHRASES_FILE.exists():
            PHRASES_FILE.write_text("# One custom term per line\nfcitx5\nZrythm\nKWin\n", encoding="utf-8")
        open_path_clean(PHRASES_FILE)

    def _open_debug_log(self) -> None:
        CONTEXT_DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        if not CONTEXT_DEBUG_LOG.exists():
            CONTEXT_DEBUG_LOG.write_text("# Context debug log (also mirrored to journalctl --user -t agy-voice-context)\n", encoding="utf-8")
        open_path_clean(CONTEXT_DEBUG_LOG)


def main() -> None:
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    if "--settings" in sys.argv[1:]:
        os.environ.pop("QT_WAYLAND_SHELL_INTEGRATION", None)
        app = QApplication(sys.argv)
        dlg = SettingsDialog()
        dlg.show()
        sys.exit(app.exec())
    # Never register this companion UI as an Fcitx5 input context (prevents stealing commit target).
    os.environ["QT_IM_MODULE"] = ""
    os.environ["QT_IM_MODULES"] = ""
    WAYLAND_FX.enable_before_app()
    app = QApplication(sys.argv)
    # Prevent LayerShellQt's QT_WAYLAND_SHELL_INTEGRATION=layer-shell from leaking to child apps.
    os.environ.pop("QT_WAYLAND_SHELL_INTEGRATION", None)
    app.setQuitOnLastWindowClosed(False)
    ui = VoiceTrayApp(app)
    app.aboutToQuit.connect(ui.cleanup)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
