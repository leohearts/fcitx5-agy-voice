#!/usr/bin/env bash
set -euo pipefail

XDG_DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
XDG_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user disable --now agy-voice-ui.service 2>/dev/null || true
fi

rm -f \
  "$HOME/.local/lib64/fcitx5/libagyvoice.so" \
  "$HOME/.local/lib/fcitx5/libagyvoice.so" \
  "$XDG_DATA/fcitx5/addon/agyvoice.conf" \
  "$XDG_DATA/applications/fcitx5-agy-voice-settings.desktop" \
  "$HOME/.local/bin/agy-voice-ctl" \
  "$XDG_CONFIG/systemd/user/agy-voice-ui.service"

rm -rf "$XDG_DATA/fcitx5-agy-voice"

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload 2>/dev/null || true
fi

echo "Uninstalled fcitx5-agy-voice (user config in $XDG_CONFIG/fcitx5-agy-voice was preserved)."
