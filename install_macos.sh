#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="$HOME/Library/Application Support/fcitx5-agy-voice/scripts"
PLIST="$HOME/Library/LaunchAgents/com.leohearts.agy-voice.plist"

python3 -m pip install --user --upgrade PyQt6 sounddevice

mkdir -p "$INSTALL_DIR" "$(dirname "$PLIST")"
for f in i18n.py daemon_discovery.py audio_capture.py voice_engine.py platform_macos.py desktop_app.py; do
  install -m 755 "$ROOT/scripts/$f" "$INSTALL_DIR/$f"
done

PY_BIN="$(command -v python3)"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.leohearts.agy-voice</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY_BIN</string>
    <string>$INSTALL_DIR/desktop_app.py</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
</dict>
</plist>
EOF

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load -w "$PLIST"

echo "Installed Antigravity Voice Input for macOS."
echo "Grant Accessibility & Microphone permissions to $PY_BIN in System Settings -> Privacy & Security."
