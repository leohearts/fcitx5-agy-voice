#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
XDG_DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
XDG_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"

if [[ -d /usr/lib64/fcitx5 ]]; then
  LIBDIR="$HOME/.local/lib64/fcitx5"
else
  LIBDIR="$HOME/.local/lib/fcitx5"
fi

SCRIPTS_DIR="$XDG_DATA/fcitx5-agy-voice/scripts"
ADDON_DIR="$XDG_DATA/fcitx5/addon"
BIN_DIR="$HOME/.local/bin"
SYSTEMD_DIR="$XDG_CONFIG/systemd/user"
CFG_DIR="$XDG_CONFIG/fcitx5-agy-voice"

"$ROOT/build.sh"

mkdir -p "$LIBDIR" "$SCRIPTS_DIR" "$ADDON_DIR" "$BIN_DIR" "$SYSTEMD_DIR" "$CFG_DIR"

install -m 755 "$ROOT/build/libagyvoice.so" "$LIBDIR/libagyvoice.so"

for py in i18n.py daemon_discovery.py audio_capture.py voice_engine.py atspi_context.py agy_voice_backend.py agy_voice_ui.py agy-voice-ctl; do
  install -m 755 "$ROOT/scripts/$py" "$SCRIPTS_DIR/$py"
done
ln -sf "$SCRIPTS_DIR/agy-voice-ctl" "$BIN_DIR/agy-voice-ctl"

sed "s|@LIB_PATH@|$LIBDIR/libagyvoice|g" "$ROOT/agyvoice.conf.in" > "$ADDON_DIR/agyvoice.conf"
chmod 644 "$ADDON_DIR/agyvoice.conf"

sed "s|@SCRIPTS_DIR@|$SCRIPTS_DIR|g" "$ROOT/agy-voice-ui.service.in" > "$SYSTEMD_DIR/agy-voice-ui.service"
chmod 644 "$SYSTEMD_DIR/agy-voice-ui.service"

if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
  systemctl --user daemon-reload
  systemctl --user enable --now agy-voice-ui.service || true
  systemctl --user restart agy-voice-ui.service || true
fi

echo "Installed fcitx5-agy-voice:"
echo "  Addon:   $LIBDIR/libagyvoice.so"
echo "  Config:  $ADDON_DIR/agyvoice.conf"
echo "  Scripts: $SCRIPTS_DIR"
echo "  CLI:     $BIN_DIR/agy-voice-ctl"
echo "  Service: $SYSTEMD_DIR/agy-voice-ui.service"
echo "Restart Fcitx5 to load the updated addon."
