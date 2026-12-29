# fcitx5-agy-voice

Context-aware voice input powered by Antigravity's local streaming speech recognition (with an optional Gemini Cloud API fallback), featuring a native Fcitx5 + Wayland caret-following overlay on Linux and lightweight tray/menu bar desktop clients for Windows and macOS.

## Why

Antigravity's built-in voice transcription handles mixed-language speech, technical terms, and context-driven error correction noticeably better than standalone Linux STT tools, because it sends surrounding text and domain context alongside the 16 kHz PCM stream.

This project exposes that same voice input pipeline system-wide through Fcitx5:
- **Zero-latency capture**: spawns `parecord` at `t=0ms` and pre-buffers PCM chunks while the local RPC stream initializes.
- **Auto-discovery**: discovers the active local Antigravity `language_server` automatically from `~/.gemini/antigravity/daemon/*.json` (verifying PID liveness and port reachability), with automatic re-discovery on restart or port change.
- **Optional cloud fallback**: supports Google's public Gemini Multimodal API (`generateContent`) when Antigravity is not running or when explicitly selected.
- **Caret-following Wayland overlay**: renders a light-themed, translucent Cairo/Pango bubble directly beside the text cursor via `zwp_input_panel_surface_v1`, with clickable `Done` / `Cancel` buttons, rounded background blur (`ext_background_effect_manager_v1`), fixed absolute line height, and scrollbar-less wheel/touch scrolling.
- **Window & input context**: reads `surroundingText` from Fcitx5, active window / focused input / browser document text via AT-SPI2 (`Atspi.Collection`), and custom vocabulary from `phrases.txt`.
- **Portable fallbacks**: cleanly degrades to a non-focus-stealing Qt floating overlay on compositors that do not expose `zwp_input_panel_surface_v1` (GNOME/Mutter, Hyprland, Sway, Weston, X11).

## Features

- **Native Fcitx5 integration**: triggers with `Ctrl+Alt+M` (configurable), commits directly via `InputContext::commitString()`, and falls back to `wl-copy` + desktop notification when no text input is focused.
- **Keyboard & pointer controls**:
  - `Space` / `Enter` or click `Done` to finish and commit;
  - `Esc` or click `Cancel` to abort cleanly;
  - Clicking `Done` immediately shrinks the bubble to a small, click-through `Processing…` indicator and commits in the background (with hard finalization timeouts to prevent stuck sessions).
- **Optional `evdev` mouse shortcuts**: disabled by default so mouse side buttons never conflict with other apps; optionally enable side-button or middle-button triggers from the tray menu.
- **System-locale UI**: automatically follows your system locale (`en` default, `zh` on `zh*` locales). Can be overridden in `settings.json` (`"language": "en"` or `"zh"`), with no language clutter in the tray menu.
- **Context diagnostics**: logs the exact `pre_cursor`, `post_cursor`, `phrases`, and AT-SPI2 text sent to the model into `journalctl --user -t agy-voice-context` and `/tmp/fcitx5-agy-voice/context_debug.log`.

## Requirements

### Runtime
- `fcitx5` (5.1+)
- `python3`, `PyQt6`, `pygobject` (`gi.repository.Atspi` for window context)
- `parecord` (PipeWire / PulseAudio), `wl-copy` (optional clipboard fallback), `notify-send` (optional)
- Either a running local Antigravity instance (`~/.gemini/antigravity/daemon/*.json`) or a Gemini API key (`GEMINI_API_KEY` or `~/.config/fcitx5-agy-voice/gemini_api_key`)

### Build
- `g++` (C++20), `gcc`, `pkg-config`, `wayland-scanner`
- `fcitx5` development headers (`fcitx5-devel` on Fedora, `libfcitx5core-dev` + `libfcitx5utils-dev` on Debian/Ubuntu, `fcitx5` on Arch)
- `wayland-client`, `wayland-protocols`, `cairo`, `pangocairo` development headers

## Installation

### Linux (Fcitx5)

```bash
git clone https://github.com/leohearts/fcitx5-agy-voice.git
cd fcitx5-agy-voice
./install.sh
```

`install.sh` builds `libagyvoice.so` and installs everything into your user home (no root required):
- Addon library: `~/.local/lib64/fcitx5/libagyvoice.so` (or `~/.local/lib/fcitx5/libagyvoice.so`)
- Addon manifest: `~/.local/share/fcitx5/addon/agyvoice.conf`
- Python scripts: `~/.local/share/fcitx5-agy-voice/scripts/`
- CLI trigger: `~/.local/bin/agy-voice-ctl`
- Systemd user service: `~/.config/systemd/user/agy-voice-ui.service`

Restart Fcitx5 after installing (on KDE Plasma 6 Wayland, toggle Virtual Keyboard off and back to Fcitx5, or log out and back in).

To uninstall on Linux:

```bash
./uninstall.sh
```

### Windows (PowerShell)

Requires Python 3.10+. No compiler, administrator privileges, or PortAudio wheels are required (audio capture uses native `winmm.dll`, text injection uses `SendInput(KEYEVENTF_UNICODE)`, and caret/context tracking uses Win32 APIs):

```powershell
git clone https://github.com/leohearts/fcitx5-agy-voice.git
cd fcitx5-agy-voice
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

### macOS

Requires Python 3.10+:

```bash
git clone https://github.com/leohearts/fcitx5-agy-voice.git
cd fcitx5-agy-voice
./install_macos.sh
```

Grant **Accessibility** (for `AXUIElement` caret/context reading, global hotkeys, and `CGEvent` text injection) and **Microphone** permissions to your Python binary in **System Settings -> Privacy & Security**.

## Usage

- Press `Ctrl+Alt+M` (or run `agy-voice-ctl toggle`, or click the tray icon) to start recording.
- Speak; live partial transcription appears in the overlay.
- Press `Space` / `Enter` or click **Done** to finalize and insert text. Press `Esc` or click **Cancel** to discard.
- Inspect captured context live:

```bash
journalctl --user -t agy-voice-context -f
```

## Configuration

Settings live in `~/.config/fcitx5-agy-voice/settings.json`:

```json
{
  "hotkey": "Control+Alt+M",
  "language": "auto",
  "provider": "auto",
  "gemini_model": "gemini-2.5-flash",
  "gemini_api_base": "https://generativelanguage.googleapis.com",
  "auto_stop_silence": false,
  "silence_duration_ms": 1500,
  "finalize_timeout_sec": 4.5,
  "context_atspi": true,
  "context_surrounding": true,
  "context_max_chars": 800,
  "debug_context": true,
  "show_floating_ui": true,
  "overlay_opacity": 0.92,
  "overlay_blur": false,
  "mouse_control_mode": "off",
  "copy_on_unfocused": true
}
```

- **`provider`**: `"auto"` (prefers live Antigravity daemon, falls back to Gemini Cloud API if a key is configured), `"antigravity"`, or `"gemini_api"`.
- **`language`**: `"auto"` (follows `LC_ALL` / `LC_MESSAGES` / `LANGUAGE` / `LANG`), `"en"`, or `"zh"`.
- **Custom vocabulary**: add one term per line in `~/.config/fcitx5-agy-voice/phrases.txt` (e.g. `Fcitx5`, `KWin`, `Zrythm`).
- **Gemini Cloud API key** (optional fallback): set `GEMINI_API_KEY` in the environment or place the key in `~/.config/fcitx5-agy-voice/gemini_api_key` (`chmod 600`).
- **AT-SPI2 window context**: requires Linux desktop accessibility (`org.a11y.Status.IsEnabled = true`, e.g. KDE System Settings -> Accessibility).

## Technical Notes

- **Wayland caret overlay & `classicui` compatibility**: on KDE Plasma Wayland (`input-method-unstable-v1`), `fcitx5`'s `classicui` listens to `wl_pointer` / `wl_touch` on the shared `wl_display` and reads `WlSurface::userData()` from `wl_proxy_get_user_data(wl_surface)` without a null check. `WaylandCaretOverlay` assigns a static 256-byte zero-initialized guard buffer as its `wl_surface` user data so `classicui` reads `nullptr` for `userData()` and returns safely, allowing native pointer clicks and touch dragging directly on our custom overlay surface without KWin scripts or compositor-specific hacks.
- **Platform & compositor support**:
  - **Linux — KDE Plasma 6 (KWin Wayland)**: native caret-following bubble via `zwp_input_panel_surface_v1` + optional rounded blur via `ext_background_effect_manager_v1`.
  - **Linux — GNOME (Mutter) / Hyprland / Sway / Weston / X11**: automatically falls back to the portable PyQt6 floating pill (verified in headless Mutter, Hyprland, Sway, and Weston test environments).
  - **Windows 10/11**: native `winmm.dll` capture, `RegisterHotKey` + `WH_KEYBOARD_LL`, `GetGUIThreadInfo` caret tracking, `WS_EX_NOACTIVATE` floating overlay, and `SendInput(KEYEVENTF_UNICODE)` text injection (verified end-to-end in a Windows 11 VM).
  - **macOS**: `AXUIElement` caret & window context, `CGEventTap` global hotkeys, and `CGEventKeyboardSetUnicodeString` text injection (`platform_macos.py` + `desktop_app.py`).

## License

MIT
