#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
XDG_DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
XDG_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"

FORCE_BUILD=0
for arg in "$@"; do
  case "$arg" in
    --build) FORCE_BUILD=1 ;;
    -h|--help)
      echo "Usage: ./install.sh [--build]"
      echo "  --build  Compile libagyvoice.so from source instead of using a prebuilt binary"
      exit 0
      ;;
  esac
done

if [[ -d /usr/lib64/fcitx5 ]]; then
  LIBDIR="$HOME/.local/lib64/fcitx5"
else
  LIBDIR="$HOME/.local/lib/fcitx5"
fi

SCRIPTS_DIR="$XDG_DATA/fcitx5-agy-voice/scripts"
ADDON_DIR="$XDG_DATA/fcitx5/addon"
APPS_DIR="$XDG_DATA/applications"
BIN_DIR="$HOME/.local/bin"
SYSTEMD_DIR="$XDG_CONFIG/systemd/user"
CFG_DIR="$XDG_CONFIG/fcitx5-agy-voice"

# Prefer compatible prebuilt libagyvoice.so from release tarballs (no compiler or -devel headers needed).
SO_SRC=""
ARCH="$(uname -m)"
PREBUILT="$ROOT/prebuilt/$ARCH/libagyvoice.so"
if [[ "$FORCE_BUILD" -eq 0 && -f "$PREBUILT" ]]; then
  if python3 -c "import ctypes, sys; ctypes.CDLL(sys.argv[1])" "$PREBUILT" 2>/dev/null; then
    SO_SRC="$PREBUILT"
    echo "Using compatible prebuilt binary ($ARCH)."
  else
    echo "Prebuilt binary is not ABI-compatible with this system; building from source..."
  fi
fi

if [[ -z "$SO_SRC" ]]; then
  "$ROOT/build.sh"
  SO_SRC="$ROOT/build/libagyvoice.so"
fi

mkdir -p "$LIBDIR" "$SCRIPTS_DIR" "$ADDON_DIR" "$APPS_DIR" "$BIN_DIR" "$SYSTEMD_DIR" "$CFG_DIR"

install -m 755 "$SO_SRC" "$LIBDIR/libagyvoice.so"

for py in i18n.py daemon_discovery.py audio_capture.py voice_engine.py atspi_context.py agy_voice_backend.py agy_voice_ui.py agy-voice-ctl; do
  install -m 755 "$ROOT/scripts/$py" "$SCRIPTS_DIR/$py"
done
ln -sf "$SCRIPTS_DIR/agy-voice-ctl" "$BIN_DIR/agy-voice-ctl"

sed "s|@LIB_PATH@|$LIBDIR/libagyvoice|g" "$ROOT/agyvoice.conf.in" > "$ADDON_DIR/agyvoice.conf"
chmod 644 "$ADDON_DIR/agyvoice.conf"

sed "s|@SCRIPTS_DIR@|$SCRIPTS_DIR|g" "$ROOT/agy-voice-ui.service.in" > "$SYSTEMD_DIR/agy-voice-ui.service"
chmod 644 "$SYSTEMD_DIR/agy-voice-ui.service"

if [[ -f "$ROOT/fcitx5-agy-voice-settings.desktop.in" ]]; then
  sed "s|@BIN_PATH@|$BIN_DIR/agy-voice-ctl|g" "$ROOT/fcitx5-agy-voice-settings.desktop.in" \
    > "$APPS_DIR/fcitx5-agy-voice-settings.desktop"
  chmod 644 "$APPS_DIR/fcitx5-agy-voice-settings.desktop"
fi

if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
  systemctl --user daemon-reload
  systemctl --user enable --now agy-voice-ui.service || true
  systemctl --user restart agy-voice-ui.service || true
fi

# Non-fatal runtime dependency check so users immediately see if anything is missing.
MISSING=()
command -v fcitx5 >/dev/null 2>&1 || MISSING+=("fcitx5")
command -v parecord >/dev/null 2>&1 || MISSING+=("parecord (pipewire-pulse / pulseaudio-utils)")
python3 -c "import PyQt6" 2>/dev/null || MISSING+=("PyQt6 (python3-pyqt6 / python-pyqt6)")

echo "Installed fcitx5-agy-voice:"
echo "  Addon:   $LIBDIR/libagyvoice.so"
echo "  Config:  $ADDON_DIR/agyvoice.conf"
echo "  Scripts: $SCRIPTS_DIR"
echo "  CLI:     $BIN_DIR/agy-voice-ctl"
echo "  App:     $APPS_DIR/fcitx5-agy-voice-settings.desktop"
echo "  Service: $SYSTEMD_DIR/agy-voice-ui.service"

if [[ ${#MISSING[@]} -gt 0 ]]; then
  echo ""
  echo "Note: missing optional/runtime dependencies: ${MISSING[*]}"
fi

echo ""
echo "Restart Fcitx5 to load the addon, then press Ctrl+Alt+M to start dictating."
