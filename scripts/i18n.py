#!/usr/bin/env python3
"""Lightweight system-locale i18n with optional settings.json 'language' override."""

import locale
import os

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
        "err_timeout": "语音识别连接超时",
        "err_recorder": "启动录音失败: {err}",
        "err_connect_timeout": "连接 Antigravity 语音流超时",
        "err_empty_audio": "未采集到有效音频",
    },
}


def resolve_lang(settings: dict | None = None) -> str:
    override = ""
    if settings:
        override = str(settings.get("language", "auto") or "auto").strip().lower()
    if override.startswith("zh"):
        return "zh"
    if override.startswith("en"):
        return "en"

    for env_key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        val = os.environ.get(env_key, "").strip().lower()
        if val:
            first = val.split(":")[0]
            return "zh" if first.startswith("zh") else "en"

    try:
        loc = (locale.getlocale()[0] or "").lower()
        if loc.startswith("zh"):
            return "zh"
    except Exception:
        pass
    return "en"


def tr(key: str, lang: str = "en", **kwargs) -> str:
    table = STRINGS.get(lang, STRINGS["en"])
    template = table.get(key, STRINGS["en"].get(key, key))
    return template.format(**kwargs) if kwargs else template
