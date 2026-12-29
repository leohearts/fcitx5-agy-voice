> Note: This talks to the local Antigravity `language_server` running on your machine. If you don't run Antigravity, you can switch the provider to the public Gemini API with your own key.



<p align="center">
<h1 align="center">fcitx5-agy-voice</h1>
<small><p align="center">
<a href='https://github.com/leohearts/fcitx5-agy-voice/releases'><img src='https://img.shields.io/github/v/release/leohearts/fcitx5-agy-voice?logo=github' /></a>
</p></small>
<b><i><p align="center">Use Antigravity's voice input anywhere on Linux through Fcitx5.</p></i></b>
</p>

<p align="center">
<img width="68%" alt="Caret-following overlay in Konsole" src="https://github.com/user-attachments/assets/2f6d1694-54ba-4fdc-ad79-45bcef718057" />
</p>
Antigravity's built-in voice input is by far the most accurate speech-to-text I've used on Linux—mostly because it feeds surrounding text and window context into the model, so mixed Chinese/English sentences and technical terms (like `Fcitx5`, `KWin`, `Zrythm`) actually come out right instead of guessing purely by sound.

This addon brings that same voice input into Fcitx5 so you can dictate into any app on Linux, without burning your agent quota.

## Features

- Works in any app through Fcitx5 (`Ctrl+Alt+M` to start, `Space`/`Enter` or click `Done` to commit, `Esc` or click `Cancel` to discard)
- Auto-discovers the running local Antigravity daemon from `~/.gemini/antigravity/daemon/*.json` (no manual port or token setup)
- Optional Gemini Cloud API fallback if Antigravity isn't running
- Caret-following overlay on KDE Plasma Wayland with clickable `Done` / `Cancel` buttons, wheel/touch scrolling, and instant `Processing…` shrink
- Reads context from Fcitx5 surrounding text, AT-SPI2 active window/input text, and your own `phrases.txt`
- Automatically matches your system language (`en` / `zh`), with a config override in `settings.json`

<details><summary>Tested on KDE Plasma 6, GNOME, Hyprland, Sway, and Weston. Full compatibility notes:</summary>

Currently tested on:

- KDE Plasma 6 (KWin Wayland) — native caret-following overlay via `zwp_input_panel_surface_v1`
- GNOME (Mutter Wayland) — works, falls back to the PyQt6 floating pill
- Hyprland — works, falls back to the PyQt6 floating pill
- Sway (wlroots) & Weston — works, falls back to the PyQt6 floating pill

It *should* also work on X11 and other desktops via the PyQt6 floating pill, as long as Fcitx5 5.1+ is running.

</details>

## Screenshots


<p align="center">
<img width="88%" alt="Full desktop with caret overlay and tray icon" src="docs/screenshots/desktop.webp" />
</p>

## Download & Install

Grab the latest release tarball from [Releases](https://github.com/leohearts/fcitx5-agy-voice/releases), or run the one-liner below.

The x86_64 release tarball ships with a prebuilt `libagyvoice.so` (tested on `glibc >= 2.35`), so on most distros you don't need a compiler or `-devel` headers. If your distro or architecture doesn't match, `install.sh` automatically compiles from source instead.

```bash
curl -fsSL https://github.com/leohearts/fcitx5-agy-voice/releases/latest/download/fcitx5-agy-voice-linux-x86_64.tar.gz \
  | tar -xz -C /tmp && /tmp/fcitx5-agy-voice/install.sh
```

Or build from source:

```bash
git clone https://github.com/leohearts/fcitx5-agy-voice.git
cd fcitx5-agy-voice
./install.sh --build
```

<details><summary>Runtime dependencies (if anything is missing):</summary>

- `fcitx5` (5.1+), `python3`, `PyQt6`, `parecord` (from `pipewire-pulse` or `pulseaudio-utils`)
- Optional: `pygobject` / `at-spi2-core` (for active window context), `wl-copy` & `notify-send` (clipboard fallback when no text box is focused)

Fedora:
```bash
sudo dnf install fcitx5 python3-pyqt6 python3-gobject pipewire-utils wl-clipboard libnotify
```

Arch Linux:
```bash
sudo pacman -S fcitx5 python-pyqt6 python-gobject libpulse wl-clipboard libnotify
```

Ubuntu / Debian:
```bash
sudo apt install fcitx5 python3-pyqt6 python3-gi gir1.2-atspi-2.0 pulseaudio-utils wl-clipboard libnotify-bin
```

If compiling from source (`--build`), you also need `g++`, `pkg-config`, `wayland-scanner`, `wayland-protocols`, and dev headers for `fcitx5`, `cairo`, `pangocairo`, and `wayland-client`.

</details>

Everything installs into `~/.local/` and `~/.config/` (no root needed). To remove it:

```bash
./uninstall.sh
```

## How to Use

1. Restart Fcitx5 after installing (on KDE Plasma Wayland, toggle Virtual Keyboard off and back to Fcitx5, or re-login).
2. Make sure Antigravity is running (or set up a Gemini API key below).
3. Focus any text box and press `Ctrl+Alt+M` (or click the microphone tray icon, or bind `agy-voice-ctl toggle` to a shortcut).
4. Speak, then press `Space` / `Enter` or click **Done** to insert the text. Press `Esc` or click **Cancel** to drop it.

> [!TIP]
> For much better recognition of technical terms and proper nouns, turn on Accessibility in your desktop settings (so apps expose text via AT-SPI2) and add terms you say often to `~/.config/fcitx5-agy-voice/phrases.txt`.
> Context debug logging is off by default; if you want to inspect what context is being sent, enable **Debug: Log Context to Journal / File** in the tray menu and run:
> ```bash
> journalctl --user -t agy-voice-context -f
> ```

<details><summary>Configuration (~/.config/fcitx5-agy-voice/settings.json):</summary>

```json
{
  "hotkey": "Control+Alt+M",
  "language": "auto",
  "provider": "auto",
  "gemini_model": "gemini-2.5-flash",
  "auto_stop_silence": false,
  "silence_duration_ms": 1500,
  "finalize_timeout_sec": 4.5,
  "context_atspi": true,
  "context_surrounding": true,
  "context_max_chars": 800,
  "debug_context": false,
  "show_floating_ui": true,
  "overlay_opacity": 0.92,
  "overlay_blur": false,
  "mouse_control_mode": "off",
  "copy_on_unfocused": true
}
```

- `provider`: `"auto"` (local Antigravity first, falls back to Gemini API if a key is set), `"antigravity"`, or `"gemini_api"`.
- `language`: `"auto"` (follows system locale), `"en"`, or `"zh"`.
- `debug_context`: `false` by default; toggle it on from the tray menu when troubleshooting AT-SPI2 context capture.
- `mouse_control_mode`: `"off"` by default so it doesn't fight with browser back/forward buttons; can be switched to `"side_buttons"` or `"middle_button"` from the tray menu if you want mouse-only control.
- To use the Gemini Cloud API fallback, export `GEMINI_API_KEY` or put your key in `~/.config/fcitx5-agy-voice/gemini_api_key` (`chmod 600`).

</details>

## How does it work ?

- **Audio & transcription**: When you hit the hotkey, the Python backend starts `parecord` right away (pre-buffering 16 kHz mono PCM so the first syllable isn't clipped), discovers the active Antigravity `language_server` from `~/.gemini/antigravity/daemon/*.json`, and opens a Connect streaming `StreamAudioTranscription` RPC with your surrounding text, AT-SPI2 window context, and `phrases.txt`.
- **Caret-following overlay on Wayland**: Standard Wayland intentionally hides global cursor coordinates from normal apps, so a separate Qt window can't follow the text cursor cleanly without compositor hacks. Instead, the Fcitx5 C++ module attaches directly to Fcitx5's privileged `wl_display` and draws a Cairo/Pango surface using `zwp_input_panel_surface_v1`.
  - One quirky detail: Fcitx5's `classicui` assumes every pointer-interactive `wl_surface` on that display belongs to itself and dereferences `WlSurface::userData()` without a null check. We attach a static 256-byte zeroed guard buffer as our surface's `user_data` so `classicui` reads `nullptr` and returns safely, letting our overlay handle pointer clicks and touch drag natively without KWin scripts.
- **Window context**: Uses `Atspi.Collection` to query `SHOWING + FOCUSED`, `SHOWING + EDITABLE`, and active `DOCUMENT_WEB` nodes directly (instead of walking hundreds of toolbar/menu widgets), reading text around the caret via `Atspi.Text.get_text`.

## Roadmap

- [x] Linux Fcitx5 addon + caret-following Wayland overlay
- [x] Auto-discovery for local Antigravity daemon
- [x] Gemini Cloud API fallback
- [x] System-locale localization (`en` / `zh`)
- [ ] Windows support
- [ ] macOS support
- [ ] Native `input-method-v2` caret overlay for Hyprland / Sway

## License

MIT
