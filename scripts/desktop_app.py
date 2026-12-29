#!/usr/bin/env python3
"""Cross-platform desktop voice overlay and tray app for Windows and macOS."""

import json
import signal
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from daemon_discovery import CONFIG_DIR
from i18n import resolve_lang, tr
from voice_engine import (
    CONTEXT_DEBUG_LOG,
    SETTINGS_FILE,
    BaseVoiceSession,
    SessionCallbacks,
    create_voice_session,
    load_settings,
    log,
)

if sys.platform == "win32":
    import platform_win as plat
elif sys.platform == "darwin":
    import platform_macos as plat
else:
    plat = None

from PyQt6.QtCore import QObject, QPoint, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

PHRASES_FILE = CONFIG_DIR / "phrases.txt"


def save_settings(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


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


def _apply_platform_no_activate(widget: QWidget, click_through: bool = False) -> None:
    if sys.platform == "win32" and plat is not None:
        try:
            plat.apply_no_activate(int(widget.winId()), click_through=click_through)
        except Exception:
            pass


def _position_near_caret(
    widget: QWidget,
    size: QSize,
    caret: tuple[int, int, int, int] | None,
    prefer_above: bool = False,
) -> bool:
    """Place widget cleanly near caret (x, y, w, h) with screen clamping; returns True if placed above."""
    app = QApplication.instance()
    screen = None
    if caret and app:
        screen = app.screenAt(QPoint(caret[0], caret[1]))
    if screen is None and app:
        screen = app.primaryScreen()
    if screen is None:
        return False

    geo: QRect = screen.availableGeometry()
    margin = 10

    if not caret:
        x = geo.x() + (geo.width() - size.width()) // 2
        y = geo.y() + geo.height() - size.height() - 20
        widget.move(x, y)
        return False

    cx, cy, _cw, ch = caret
    if sys.platform == "win32":
        # Win32 GetGUIThreadInfo/ClientToScreen returns physical pixels; Qt move() uses logical pixels.
        dpr = screen.devicePixelRatio() or 1.0
        if dpr != 1.0:
            cx = int(round(cx / dpr))
            cy = int(round(cy / dpr))
            ch = int(round(ch / dpr))
    x = max(geo.x() + margin, min(cx - 12, geo.x() + geo.width() - size.width() - margin))
    below_y = cy + ch + 8
    above_y = cy - size.height() - 8

    placed_above = prefer_above
    if not prefer_above and below_y + size.height() <= geo.y() + geo.height() - margin:
        y = below_y
        placed_above = False
    elif above_y >= geo.y() + margin:
        y = above_y
        placed_above = True
    else:
        y = max(geo.y() + margin, min(below_y, geo.y() + geo.height() - size.height() - margin))
    widget.move(x, y)
    return placed_above


class MiniIndicator(QWidget):
    """Tiny, low-opacity, click-through Antigravity-style Processing… pill."""

    def __init__(self, lang: str = "en") -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self._lang = lang
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)

        self.card = QFrame()
        self.card.setObjectName("miniCard")
        self.card.setStyleSheet(
            """
            #miniCard {
                background-color: rgba(255, 255, 255, 220);
                border: 1px solid rgba(15, 23, 42, 28);
                border-radius: 14px;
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
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(14)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(15, 23, 42, 26))
        self.card.setGraphicsEffect(shadow)

        row = QHBoxLayout(self.card)
        row.setContentsMargins(11, 5, 13, 5)
        row.setSpacing(6)

        self.dot = QLabel()
        self.dot.setObjectName("miniDot")
        self.dot.setFixedSize(6, 6)
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.label = QLabel(tr("processing", self._lang))
        self.label.setObjectName("miniText")
        row.addWidget(self.label, 0, Qt.AlignmentFlag.AlignVCenter)

        outer.addWidget(self.card)
        self._is_error = False
        self._auto_hide = QTimer(self)
        self._auto_hide.setSingleShot(True)
        self._auto_hide.timeout.connect(self.dismiss)
        self.hide()

    def mousePressEvent(self, event) -> None:
        if self._is_error:
            self.dismiss()
            event.accept()
            return
        super().mousePressEvent(event)

    def show_mini(
        self,
        text: str = "",
        caret: tuple[int, int, int, int] | None = None,
        auto_hide_ms: int = 0,
        is_error: bool = False,
    ) -> None:
        self._auto_hide.stop()
        was_error = self._is_error
        self._is_error = is_error
        if was_error != is_error:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not is_error)
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, not is_error)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if is_error else Qt.CursorShape.ArrowCursor
        )
        self.label.setText(text or tr("processing", self._lang))
        if is_error:
            self.dot.setStyleSheet("background-color: #DC2626; border-radius: 3px;")
            self.label.setStyleSheet("color: #991B1B; font-size: 11px; font-weight: 500;")
        else:
            self.dot.setStyleSheet("background-color: #3B82F6; border-radius: 3px;")
            self.label.setStyleSheet("color: #334155; font-size: 11px; font-weight: 500;")
        self.layout().activate()
        sz = QSize(min(520, max(112, self.sizeHint().width())), 44)
        self.setFixedSize(sz)
        _position_near_caret(self, sz, caret)
        if not self.isVisible():
            self.show()
            _apply_platform_no_activate(self, click_through=not is_error)
        elif was_error != is_error:
            _apply_platform_no_activate(self, click_through=not is_error)
        if auto_hide_ms > 0:
            self._auto_hide.start(auto_hide_ms)

    def dismiss(self) -> None:
        self._auto_hide.stop()
        if self.isVisible():
            self.hide()


class CaretVoiceOverlay(QWidget):
    """Antigravity-style light pill/card that follows the text caret without stealing focus."""

    MIN_WIDTH = 280
    MAX_WIDTH = 480
    MAX_TEXT_HEIGHT = 204

    def __init__(self, on_done, on_cancel, lang: str = "en") -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self._lang = lang
        self._caret: tuple[int, int, int, int] | None = None
        self._session_max_w = 0
        self._session_max_h = 0
        self._placed_above = False
        self._font_px = 0
        self._opacity = 0.92

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)

        self.card = QFrame()
        self.card.setObjectName("card")
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(20)
        shadow.setOffset(0, 3)
        shadow.setColor(QColor(15, 23, 42, 34))
        self.card.setGraphicsEffect(shadow)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 8, 9, 8)
        card_layout.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(7)

        self.dot = QLabel()
        self.dot.setObjectName("dot")
        self.dot.setFixedSize(6, 6)
        header.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.meta_label = QLabel(tr("listening", self._lang))
        self.meta_label.setObjectName("metaLabel")
        header.addWidget(self.meta_label, 0, Qt.AlignmentFlag.AlignVCenter)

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
        self.transcript.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.transcript.document().setDocumentMargin(1)
        self.transcript.hide()
        card_layout.addWidget(self.transcript)

        outer.addWidget(self.card)
        self.apply_appearance(0.92, radius=20)
        self.hide()

    def apply_appearance(self, opacity: float, radius: int = 20) -> None:
        self._opacity = max(0.35, min(1.0, float(opacity)))
        bg_alpha = int(round(self._opacity * 255))
        self.card.setStyleSheet(
            f"""
            #card {{
                background-color: rgba(255, 255, 255, {bg_alpha});
                border: 1px solid rgba(15, 23, 42, 28);
                border-radius: {radius}px;
            }}
            QLabel#dot {{
                background-color: rgba(239, 68, 68, 185);
                border-radius: 3px;
            }}
            QLabel#metaLabel {{
                color: #64748B;
                font-size: 11px;
                font-weight: 500;
            }}
            QTextEdit#transcript {{
                background: transparent;
                border: none;
                color: #0F172A;
                padding: 0px;
            }}
            QPushButton#doneBtn {{
                background-color: rgba(37, 99, 235, 34);
                color: #1D4ED8;
                border: 1px solid rgba(37, 99, 235, 62);
                border-radius: 12px;
                padding: 0px 12px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton#doneBtn:hover {{
                background-color: rgba(37, 99, 235, 60);
            }}
            QPushButton#cancelBtn {{
                background-color: rgba(15, 23, 42, 14);
                color: #475569;
                border: 1px solid rgba(148, 163, 184, 72);
                border-radius: 12px;
                padding: 0px 11px;
                font-size: 11px;
                font-weight: 500;
            }}
            QPushButton#cancelBtn:hover {{
                background-color: rgba(15, 23, 42, 28);
                color: #0F172A;
            }}
            """
        )

    def start_session(self, caret: tuple[int, int, int, int] | None, opacity: float) -> None:
        self._caret = caret
        self._session_max_w = 0
        self._session_max_h = 0
        self._placed_above = False
        self.meta_label.setText(tr("listening", self._lang))
        self.transcript.clear()
        self.transcript.hide()
        self.apply_appearance(opacity, radius=20)
        self.layout().activate()
        self._header_min_w = max(self.MIN_WIDTH, self.sizeHint().width() + 10)
        sz = QSize(self._header_min_w, 60)
        self.setFixedSize(sz)
        self._placed_above = _position_near_caret(self, sz, self._caret, prefer_above=False)
        if not self.isVisible():
            self.show()
            _apply_platform_no_activate(self, click_through=False)

    def update_text(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        n = len(clean)
        self.meta_label.setText(tr("chars_fmt", self._lang, n=n))
        px = 15 if n <= 48 else (14 if n <= 120 else 13)
        if px != self._font_px:
            self._font_px = px
            f = self.transcript.font()
            f.setPixelSize(px)
            self.transcript.setFont(f)

        self.apply_appearance(self._opacity, radius=18)
        self.transcript.setPlainText(clean[-1800:])
        min_w = getattr(self, "_header_min_w", self.MIN_WIDTH)
        target_w = min_w if n < 14 else max(min_w, self.MAX_WIDTH)
        target_w = max(target_w, self._session_max_w)
        inner_w = target_w - 44
        self.transcript.setFixedWidth(inner_w)
        self.transcript.document().setTextWidth(inner_w - 4)
        doc_h = int(self.transcript.document().size().height()) + 6
        text_h = max(24, min(doc_h, self.MAX_TEXT_HEIGHT))
        total_h = max(64 + text_h, self._session_max_h)
        self._session_max_w = target_w
        self._session_max_h = total_h
        self.transcript.setFixedHeight(max(text_h, total_h - 64))
        if not self.transcript.isVisible():
            self.transcript.show()
        sb = self.transcript.verticalScrollBar()
        if sb:
            sb.setValue(sb.maximum())

        sz = QSize(target_w, total_h)
        self.setFixedSize(sz)
        self._placed_above = _position_near_caret(
            self, sz, self._caret, prefer_above=self._placed_above
        )

    def hide_and_reset(self) -> None:
        if self.isVisible():
            self.hide()
        self._session_max_w = 0
        self._session_max_h = 0
        self._placed_above = False


class EngineBridge(QObject):
    sig_recording = pyqtSignal(str)
    sig_partial = pyqtSignal(str)
    sig_finalizing = pyqtSignal(str)
    sig_final = pyqtSignal(str)
    sig_error = pyqtSignal(str)
    sig_idle = pyqtSignal()
    sig_hotkey_toggle = pyqtSignal()
    sig_hotkey_finish = pyqtSignal()
    sig_hotkey_cancel = pyqtSignal()


class DesktopVoiceApp:
    def __init__(self, app: QApplication) -> None:
        self.app = app
        self._state = "idle"
        self._session: BaseVoiceSession | None = None
        self._last_caret: tuple[int, int, int, int] | None = None

        cfg = load_settings()
        self.lang = resolve_lang(cfg)

        self.bridge = EngineBridge()
        self.bridge.sig_recording.connect(self._on_recording)
        self.bridge.sig_partial.connect(self._on_partial)
        self.bridge.sig_finalizing.connect(self._on_finalizing)
        self.bridge.sig_final.connect(self._on_final)
        self.bridge.sig_error.connect(self._on_error)
        self.bridge.sig_idle.connect(self._on_idle)
        self.bridge.sig_hotkey_toggle.connect(self.toggle)
        self.bridge.sig_hotkey_finish.connect(self.finish)
        self.bridge.sig_hotkey_cancel.connect(self.cancel)

        self.mini = MiniIndicator(lang=self.lang)
        self.overlay = CaretVoiceOverlay(
            on_done=self.finish, on_cancel=self.cancel, lang=self.lang
        )

        self.icon_idle = make_tray_icon(False)
        self.icon_rec = make_tray_icon(True)
        self.tray = QSystemTrayIcon(self.icon_idle)
        self.tray.setToolTip(tr("tray_tooltip", self.lang))
        self.tray.activated.connect(self._on_tray_activated)
        self._build_menu(cfg)
        self.tray.show()

        self.hotkey_listener = None
        if sys.platform == "win32" and plat is not None:
            self.hotkey_listener = plat.WinHotkeyListener(
                str(cfg.get("hotkey", "Control+Alt+M")),
                on_toggle=self.bridge.sig_hotkey_toggle.emit,
                on_finish=self.bridge.sig_hotkey_finish.emit,
                on_cancel=self.bridge.sig_hotkey_cancel.emit,
                is_recording=lambda: self._state == "recording",
            )
            self.hotkey_listener.start()
        elif sys.platform == "darwin" and plat is not None:
            self.hotkey_listener = plat.MacHotkeyListener(
                str(cfg.get("hotkey", "Control+Alt+M")),
                on_toggle=self.bridge.sig_hotkey_toggle.emit,
                on_finish=self.bridge.sig_hotkey_finish.emit,
                on_cancel=self.bridge.sig_hotkey_cancel.emit,
                is_recording=lambda: self._state == "recording",
            )
            self.hotkey_listener.start()

    def _build_menu(self, cfg: dict) -> None:
        menu = QMenu()
        act_toggle = QAction(tr("menu_toggle", self.lang), menu)
        act_toggle.triggered.connect(self.toggle)
        menu.addAction(act_toggle)
        menu.addSeparator()

        opacity_menu = QMenu(tr("menu_opacity", self.lang), menu)
        op_group = QActionGroup(opacity_menu)
        op_group.setExclusive(True)
        cur_op = round(float(cfg.get("overlay_opacity", 0.92)), 2)
        for key, val in [
            ("op_50", 0.50),
            ("op_62", 0.62),
            ("op_75", 0.75),
            ("op_88", 0.88),
            ("op_95", 0.95),
        ]:
            act = QAction(tr(key, self.lang), opacity_menu)
            act.setCheckable(True)
            act.setChecked(abs(cur_op - val) < 0.04)
            act.triggered.connect(lambda checked, v=val: checked and self._set_opacity(v))
            op_group.addAction(act)
            opacity_menu.addAction(act)
        menu.addMenu(opacity_menu)

        provider_menu = QMenu(tr("menu_provider", self.lang), menu)
        prov_group = QActionGroup(provider_menu)
        prov_group.setExclusive(True)
        cur_prov = str(cfg.get("provider", "auto"))
        for key, val in [
            ("prov_auto", "auto"),
            ("prov_agy", "antigravity"),
            ("prov_gemini", "gemini_api"),
        ]:
            act = QAction(tr(key, self.lang), provider_menu)
            act.setCheckable(True)
            act.setChecked(cur_prov == val)
            act.triggered.connect(lambda checked, p=val: checked and self._set_provider(p))
            prov_group.addAction(act)
            provider_menu.addAction(act)
        menu.addMenu(provider_menu)

        menu.addSeparator()
        act_phrases = QAction(tr("menu_phrases", self.lang), menu)
        act_phrases.triggered.connect(self._open_phrases)
        menu.addAction(act_phrases)

        act_settings = QAction(tr("menu_settings", self.lang), menu)
        act_settings.triggered.connect(self._open_settings)
        menu.addAction(act_settings)

        act_log = QAction(tr("menu_debug_log", self.lang), menu)
        act_log.triggered.connect(self._open_debug_log)
        menu.addAction(act_log)

        menu.addSeparator()
        act_quit = QAction(tr("menu_quit", self.lang), menu)
        act_quit.triggered.connect(self.app.quit)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.MiddleClick,
        ):
            self.toggle()

    def _set_opacity(self, val: float) -> None:
        cfg = load_settings()
        cfg["overlay_opacity"] = val
        save_settings(cfg)

    def _set_provider(self, prov: str) -> None:
        cfg = load_settings()
        cfg["provider"] = prov
        save_settings(cfg)

    def _open_phrases(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if not PHRASES_FILE.exists():
            PHRASES_FILE.write_text("# One custom term per line\nAntigravity\n", encoding="utf-8")
        if plat:
            plat.open_path(PHRASES_FILE)

    def _open_settings(self) -> None:
        load_settings()
        if plat:
            plat.open_path(SETTINGS_FILE)

    def _open_debug_log(self) -> None:
        CONTEXT_DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        if not CONTEXT_DEBUG_LOG.exists():
            CONTEXT_DEBUG_LOG.write_text("# Context debug log\n", encoding="utf-8")
        if plat:
            plat.open_path(CONTEXT_DEBUG_LOG)

    def toggle(self) -> None:
        if self._state == "recording":
            self.finish()
        elif self._state == "idle":
            self.start()

    def start(self) -> None:
        if self._state != "idle":
            return
        self._last_caret = plat.get_caret_rect() if plat else None
        cbs = SessionCallbacks(
            on_recording=self.bridge.sig_recording.emit,
            on_partial=self.bridge.sig_partial.emit,
            on_finalizing=self.bridge.sig_finalizing.emit,
            on_final=self.bridge.sig_final.emit,
            on_error=self.bridge.sig_error.emit,
            on_idle=self.bridge.sig_idle.emit,
        )
        collector = plat.collect_active_window_context if plat else None
        session = create_voice_session("", "", cbs, collector)
        if not session:
            return
        self._session = session
        session.start()

    def finish(self) -> None:
        if self._state != "recording" or not self._session:
            return
        self._state = "finalizing"
        self.overlay.hide_and_reset()
        self.mini.show_mini(tr("processing", self.lang), caret=self._last_caret, auto_hide_ms=6500)
        self._session.stop()

    def cancel(self) -> None:
        if self._state not in ("recording", "finalizing"):
            return
        self._state = "idle"
        self.tray.setIcon(self.icon_idle)
        self.overlay.hide_and_reset()
        self.mini.show_mini(tr("cancelled", self.lang), caret=self._last_caret, auto_hide_ms=320)
        if self._session:
            self._session.cancel(sync=False)
            self._session = None

    def _on_recording(self, _text: str) -> None:
        cfg = load_settings()
        self._state = "recording"
        self.mini.dismiss()
        self.tray.setIcon(self.icon_rec)
        if cfg.get("show_floating_ui", True):
            self.overlay.start_session(
                self._last_caret, float(cfg.get("overlay_opacity", 0.92))
            )

    def _on_partial(self, text: str) -> None:
        if self._state == "recording":
            self.overlay.update_text(text)

    def _on_finalizing(self, text: str) -> None:
        if self._state == "recording":
            self._state = "finalizing"
            self.overlay.hide_and_reset()
            self.mini.show_mini(text, caret=self._last_caret, auto_hide_ms=6500)

    def _on_final(self, text: str) -> None:
        self._state = "idle"
        self.tray.setIcon(self.icon_idle)
        self.overlay.hide_and_reset()
        self.mini.dismiss()
        if text and plat:
            threading.Thread(target=plat.commit_text, args=(text,), daemon=True).start()

    def _on_error(self, msg: str) -> None:
        self._state = "idle"
        self.tray.setIcon(self.icon_idle)
        self.overlay.hide_and_reset()
        self.mini.show_mini(msg, caret=self._last_caret, auto_hide_ms=4000, is_error=True)

    def _on_idle(self) -> None:
        if self._state != "idle":
            self._state = "idle"
            self.tray.setIcon(self.icon_idle)
            self.overlay.hide_and_reset()
            self.mini.dismiss()

    def cleanup(self) -> None:
        if self.hotkey_listener:
            self.hotkey_listener.stop()
        if self._session and not self._session.done_event.is_set():
            self._session.cancel(sync=True)


def run_smoke_test() -> int:
    """Headless/VM end-to-end smoke test verifying platform adapter + UI + mock stream."""
    app = QApplication(sys.argv)
    ui = DesktopVoiceApp(app)
    caret = plat.get_caret_rect() if plat else None
    ctx = plat.collect_active_window_context(400) if plat else {}
    print("PLATFORM:", sys.platform)
    print("CARET:", caret)
    print("CONTEXT:", json.dumps(ctx, ensure_ascii=False))

    # Exercise full visual lifecycle (recording -> partial -> finalizing -> idle)
    ui._last_caret = caret
    ui._on_recording("Listening…")
    QTimer.singleShot(300, lambda: ui._on_partial("Smoke test partial transcript across Windows/macOS."))
    QTimer.singleShot(700, lambda: ui._on_finalizing("Processing…"))
    QTimer.singleShot(1100, lambda: (ui._on_idle(), app.quit()))
    app.exec()
    ui.cleanup()
    print("DESKTOP_SMOKE_OK")
    return 0


def main() -> None:
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    if "--smoke-test" in sys.argv:
        sys.exit(run_smoke_test())
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    ui = DesktopVoiceApp(app)
    app.aboutToQuit.connect(ui.cleanup)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
