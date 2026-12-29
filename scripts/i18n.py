#!/usr/bin/env python3
"""Lightweight system-locale i18n with optional settings.json 'language' override."""

import ctypes
import locale
import os
import sys

STRINGS = {
    "en": {
        "tray_tooltip": "Antigravity Voice Input (click to start/finish)",
        "menu_toggle": "Start / Finish Recording",
        "menu_blur": "Background Blur",
        "menu_opacity": "Overlay Opacity",
        "op_50": "50% (Frosted Light)",
        "op_62": "62% (Standard Frosted)",
        "op_75": "75% (Soft)",
        "op_88": "88% (Clear)",
        "op_95": "95% (High Clarity)",
        "menu_show_ui": "Show Floating Overlay",
        "menu_mouse": "Mouse Shortcuts (evdev)",
        "mouse_off": "Off (Default)",
        "mouse_side": "Side Buttons (Forward: Start/Done · Back: Cancel)",
        "mouse_middle": "Middle Button (Start / Done)",
        "menu_provider": "Transcription Provider",
        "prov_auto": "Auto (Antigravity → Gemini API)",
        "prov_agy": "Antigravity Local Daemon",
        "prov_gemini": "Gemini Cloud API",
        "menu_silence": "Auto-stop on Silence",
        "menu_atspi": "Read Active Window Context (AT-SPI2)",
        "menu_debug": "Debug: Log Context to Journal / File",
        "menu_phrases": "Edit Custom Phrases (phrases.txt)",
        "menu_settings": "Edit Settings (settings.json)",
        "menu_debug_log": "Open Context Debug Log",
        "menu_quit": "Quit Tray UI",
        "listening": "Listening…",
        "processing": "Processing…",
        "cancelled": "Cancelled",
        "done": "Done",
        "cancel": "Cancel",
        "chars_fmt": "{n} chars",
        "error": "Error",
        "copied_title": "Copied to clipboard (no focused input)",
        "err_no_backend": "No running Antigravity daemon found (and no Gemini API key configured)",
        "err_no_gemini_key": "Gemini API key not configured (set GEMINI_API_KEY or ~/.config/fcitx5-agy-voice/gemini_api_key)",
        "err_concurrent": "Concurrent audio stream limit reached; wait for the previous session to close",
        "err_quota": "Daily voice dictation limit reached. Try again later.",
        "err_quota_reset": "Daily voice dictation limit reached (resets in {reset}).",
        "err_timeout": "Voice transcription connection timed out",
        "err_recorder": "Failed to start audio capture: {err}",
        "err_connect_timeout": "Timed out connecting to Antigravity voice stream",
        "err_empty_audio": "No audio captured",
    },
    "zh": {
        "tray_tooltip": "Antigravity 语音输入（左键点按开始/结束）",
        "menu_toggle": "开始 / 结束录音",
        "menu_blur": "背景磨砂模糊",
        "menu_opacity": "悬浮窗透明度",
        "op_50": "50%（通透磨砂）",
        "op_62": "62%（标准磨砂）",
        "op_75": "75%（柔和）",
        "op_88": "88%（清晰）",
        "op_95": "95%（高清晰）",
        "menu_show_ui": "显示悬浮操作条",
        "menu_mouse": "鼠标快捷控制 (evdev)",
        "mouse_off": "关闭（默认）",
        "mouse_side": "侧键（前进 开始/完成 · 后退 取消）",
        "mouse_middle": "中键（开始 / 完成）",
        "menu_provider": "识别引擎",
        "prov_auto": "自动（优先 Antigravity，备用 Gemini API）",
        "prov_agy": "仅 Antigravity 本地服务",
        "prov_gemini": "仅 Gemini Cloud API",
        "menu_silence": "静音停顿自动结束",
        "menu_atspi": "读取当前窗口文字语境 (AT-SPI2)",
        "menu_debug": "调试：输出语境到 journal / 日志",
        "menu_phrases": "编辑个人词表 (phrases.txt)",
        "menu_settings": "编辑配置文件 (settings.json)",
        "menu_debug_log": "打开语境调试日志",
        "menu_quit": "退出托盘界面",
        "listening": "聆听中…",
        "processing": "处理中…",
        "cancelled": "已取消",
        "done": "完成",
        "cancel": "取消",
        "chars_fmt": "{n} 字",
        "error": "错误",
        "copied_title": "已复制到剪贴板（无焦点输入框）",
        "err_no_backend": "未检测到运行中的 Antigravity 服务（且未配置 Gemini API Key）",
        "err_no_gemini_key": "未配置 Gemini API Key（请设置 GEMINI_API_KEY 或 ~/.config/fcitx5-agy-voice/gemini_api_key）",
        "err_concurrent": "云端并发语音流已达上限，请等待旧会话释放后再试",
        "err_quota": "今日语音听写额度已用完，请稍后再试。",
        "err_quota_reset": "今日语音听写额度已用完（约 {reset} 后重置）。",
        "err_timeout": "语音识别连接超时",
        "err_recorder": "启动录音失败: {err}",
        "err_connect_timeout": "连接 Antigravity 语音流超时",
        "err_empty_audio": "未采集到有效音频",
    },
    "es": {
        "tray_tooltip": "Entrada de voz Antigravity (clic para iniciar/terminar)",
        "menu_toggle": "Iniciar / Terminar grabación",
        "menu_blur": "Desenfoque de fondo",
        "menu_opacity": "Opacidad de la ventana flotante",
        "op_50": "50% (Esmerilado suave)",
        "op_62": "62% (Esmerilado estándar)",
        "op_75": "75% (Suave)",
        "op_88": "88% (Claro)",
        "op_95": "95% (Alta nitidez)",
        "menu_show_ui": "Mostrar ventana flotante",
        "menu_mouse": "Atajos de ratón (evdev)",
        "mouse_off": "Desactivado (predeterminado)",
        "mouse_side": "Botones laterales (Avanzar: Iniciar/Listo · Atrás: Cancelar)",
        "mouse_middle": "Botón central (Iniciar / Listo)",
        "menu_provider": "Motor de transcripción",
        "prov_auto": "Automático (Antigravity → Gemini API)",
        "prov_agy": "Servicio local de Antigravity",
        "prov_gemini": "Gemini Cloud API",
        "menu_silence": "Detener automáticamente en silencio",
        "menu_atspi": "Leer contexto de la ventana activa (AT-SPI2)",
        "menu_debug": "Depuración: registrar contexto en journal / archivo",
        "menu_phrases": "Editar frases personalizadas (phrases.txt)",
        "menu_settings": "Editar configuración (settings.json)",
        "menu_debug_log": "Abrir registro de contexto",
        "menu_quit": "Salir del icono de bandeja",
        "listening": "Escuchando…",
        "processing": "Procesando…",
        "cancelled": "Cancelado",
        "done": "Listo",
        "cancel": "Cancelar",
        "chars_fmt": "{n} car.",
        "error": "Error",
        "copied_title": "Copiado al portapapeles (sin campo enfocado)",
        "err_no_backend": "No se encontró el servicio local de Antigravity (ni una clave de Gemini API)",
        "err_no_gemini_key": "Clave de Gemini API no configurada (define GEMINI_API_KEY o ~/.config/fcitx5-agy-voice/gemini_api_key)",
        "err_concurrent": "Límite de flujos de audio concurrentes alcanzado; espera a que cierre la sesión anterior",
        "err_quota": "Límite diario de dictado por voz alcanzado. Inténtalo más tarde.",
        "err_quota_reset": "Límite diario de dictado alcanzado (se restablece en {reset}).",
        "err_timeout": "Tiempo de espera agotado en la transcripción de voz",
        "err_recorder": "No se pudo iniciar la captura de audio: {err}",
        "err_connect_timeout": "Tiempo de espera agotado al conectar con Antigravity",
        "err_empty_audio": "No se capturó audio",
    },
    "ja": {
        "tray_tooltip": "Antigravity 音声入力（クリックで開始 / 完了）",
        "menu_toggle": "録音を開始 / 完了",
        "menu_blur": "背景のぼかし",
        "menu_opacity": "フローティング表示の不透明度",
        "op_50": "50%（薄いすりガラス）",
        "op_62": "62%（標準すりガラス）",
        "op_75": "75%（ソフト）",
        "op_88": "88%（くっきり）",
        "op_95": "95%（高視認性）",
        "menu_show_ui": "フローティング表示を有効にする",
        "menu_mouse": "マウスショートカット (evdev)",
        "mouse_off": "オフ（既定）",
        "mouse_side": "サイドボタン（進む: 開始/完了 · 戻る: キャンセル）",
        "mouse_middle": "中央ボタン（開始 / 完了）",
        "menu_provider": "音声認識プロバイダー",
        "prov_auto": "自動（Antigravity → Gemini API）",
        "prov_agy": "Antigravity ローカルサービス",
        "prov_gemini": "Gemini Cloud API",
        "menu_silence": "無音時に自動終了",
        "menu_atspi": "アクティブウィンドウの文脈を取得 (AT-SPI2)",
        "menu_debug": "デバッグ：文脈を journal / ログに出力",
        "menu_phrases": "カスタム語句を編集 (phrases.txt)",
        "menu_settings": "設定を編集 (settings.json)",
        "menu_debug_log": "文脈デバッグログを開く",
        "menu_quit": "トレイ UI を終了",
        "listening": "聞き取り中…",
        "processing": "処理中…",
        "cancelled": "キャンセル",
        "done": "完了",
        "cancel": "キャンセル",
        "chars_fmt": "{n} 文字",
        "error": "エラー",
        "copied_title": "クリップボードにコピーしました（入力欄未フォーカス）",
        "err_no_backend": "起動中の Antigravity サービスが見つかりません（Gemini API キーも未設定）",
        "err_no_gemini_key": "Gemini API キーが未設定です（GEMINI_API_KEY または ~/.config/fcitx5-agy-voice/gemini_api_key を設定してください）",
        "err_concurrent": "同時音声ストリーム数の上限に達しました。前のセッションの終了をお待ちください",
        "err_quota": "1日の音声入力の上限に達しました。しばらくしてからお試しください。",
        "err_quota_reset": "1日の音声入力の上限に達しました（約 {reset} 後にリセット）。",
        "err_timeout": "音声認識の接続がタイムアウトしました",
        "err_recorder": "録音の開始に失敗しました: {err}",
        "err_connect_timeout": "Antigravity 音声ストリームへの接続がタイムアウトしました",
        "err_empty_audio": "音声が取得できませんでした",
    },
    "ru": {
        "tray_tooltip": "Голосовой ввод Antigravity (нажмите для старта/завершения)",
        "menu_toggle": "Начать / Завершить запись",
        "menu_blur": "Размытие фона",
        "menu_opacity": "Прозрачность окна",
        "op_50": "50% (Лёгкое стекло)",
        "op_62": "62% (Стандартное стекло)",
        "op_75": "75% (Мягко)",
        "op_88": "88% (Чётко)",
        "op_95": "95% (Макс. чёткость)",
        "menu_show_ui": "Показывать плавающее окно",
        "menu_mouse": "Кнопки мыши (evdev)",
        "mouse_off": "Выкл. (по умолчанию)",
        "mouse_side": "Боковые (Вперёд: Старт/Готово · Назад: Отмена)",
        "mouse_middle": "Средняя кнопка (Старт / Готово)",
        "menu_provider": "Движок распознавания",
        "prov_auto": "Авто (Antigravity → Gemini API)",
        "prov_agy": "Локальная служба Antigravity",
        "prov_gemini": "Gemini Cloud API",
        "menu_silence": "Автозавершение при тишине",
        "menu_atspi": "Читать контекст активного окна (AT-SPI2)",
        "menu_debug": "Отладка: писать контекст в journal / файл",
        "menu_phrases": "Словарь фраз (phrases.txt)",
        "menu_settings": "Настройки (settings.json)",
        "menu_debug_log": "Открыть журнал контекста",
        "menu_quit": "Закрыть значок в трее",
        "listening": "Слушаю…",
        "processing": "Обработка…",
        "cancelled": "Отменено",
        "done": "Готово",
        "cancel": "Отмена",
        "chars_fmt": "{n} симв.",
        "error": "Ошибка",
        "copied_title": "Скопировано в буфер (нет поля ввода)",
        "err_no_backend": "Локальная служба Antigravity не найдена (и не задан ключ Gemini API)",
        "err_no_gemini_key": "Не задан ключ Gemini API (укажите GEMINI_API_KEY или ~/.config/fcitx5-agy-voice/gemini_api_key)",
        "err_concurrent": "Достигнут лимит параллельных аудиопотоков; подождите завершения предыдущего",
        "err_quota": "Достигнут дневной лимит голосового ввода. Попробуйте позже.",
        "err_quota_reset": "Достигнут дневной лимит голосового ввода (сброс через {reset}).",
        "err_timeout": "Превышено время ожидания распознавания речи",
        "err_recorder": "Не удалось запустить запись звука: {err}",
        "err_connect_timeout": "Превышено время ожидания подключения к Antigravity",
        "err_empty_audio": "Звук не записан",
    },
}

LISTENING_LABELS = frozenset(t["listening"] for t in STRINGS.values()) | {"正在聆听..."}

_LANG_PREFIXES = (
    ("zh", "zh"),
    ("chinese", "zh"),
    ("es", "es"),
    ("spanish", "es"),
    ("ja", "ja"),
    ("jp", "ja"),
    ("japanese", "ja"),
    ("ru", "ru"),
    ("russian", "ru"),
    ("en", "en"),
    ("english", "en"),
)


def _match_lang(raw: str) -> str | None:
    s = (raw or "").strip().lower()
    if not s or s == "auto":
        return None
    first = s.split(":")[0]
    for prefix, code in _LANG_PREFIXES:
        if first.startswith(prefix):
            return code
    return None


def _windows_locale() -> str:
    if sys.platform != "win32":
        return ""
    try:
        buf = ctypes.create_unicode_buffer(85)
        if ctypes.windll.kernel32.GetUserDefaultLocaleName(buf, len(buf)) > 0:
            return buf.value
    except Exception:
        pass
    return ""


def resolve_lang(settings: dict | None = None) -> str:
    if settings:
        matched = _match_lang(str(settings.get("language", "auto") or "auto"))
        if matched:
            return matched

    for env_key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return _match_lang(val) or "en"

    win_loc = _windows_locale()
    if win_loc:
        return _match_lang(win_loc) or "en"

    try:
        loc = locale.getlocale()[0] or ""
        matched = _match_lang(loc)
        if matched:
            return matched
    except Exception:
        pass
    return "en"


def tr(key: str, lang: str = "en", **kwargs) -> str:
    table = STRINGS.get(lang, STRINGS["en"])
    template = table.get(key, STRINGS["en"].get(key, key))
    return template.format(**kwargs) if kwargs else template
