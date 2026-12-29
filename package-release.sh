#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
VERSION="${1:-v0.2.0}"
ARCH="$(uname -m)"
DIST="$ROOT/dist"
PKG_NAME="fcitx5-agy-voice"

"$ROOT/build.sh"

rm -rf "$DIST"
mkdir -p "$DIST"

# 1. Linux package (prebuilt x86_64 addon + full source fallback)
STAGE_LINUX="$DIST/${PKG_NAME}"
mkdir -p "$STAGE_LINUX/prebuilt/$ARCH" "$STAGE_LINUX/src" "$STAGE_LINUX/protocols" "$STAGE_LINUX/scripts"
install -m 755 "$ROOT/build/libagyvoice.so" "$STAGE_LINUX/prebuilt/$ARCH/libagyvoice.so"
cp -a "$ROOT/src/"* "$STAGE_LINUX/src/"
cp -a "$ROOT/protocols/"* "$STAGE_LINUX/protocols/"
for f in i18n.py daemon_discovery.py audio_capture.py voice_engine.py atspi_context.py agy_voice_backend.py agy_voice_ui.py agy-voice-ctl; do
  cp -a "$ROOT/scripts/$f" "$STAGE_LINUX/scripts/$f"
done
cp -a "$ROOT/build.sh" "$ROOT/install.sh" "$ROOT/uninstall.sh" \
      "$ROOT/agyvoice.conf.in" "$ROOT/agy-voice-ui.service.in" \
      "$ROOT/fcitx5-agy-voice-settings.desktop.in" \
      "$ROOT/README.md" "$ROOT/LICENSE" "$STAGE_LINUX/"

LINUX_TAR="${PKG_NAME}-${VERSION}-linux-${ARCH}.tar.gz"
LINUX_LATEST="${PKG_NAME}-linux-${ARCH}.tar.gz"
tar -C "$DIST" -czf "$DIST/$LINUX_TAR" "$PKG_NAME"
cp -f "$DIST/$LINUX_TAR" "$DIST/$LINUX_LATEST"
rm -rf "$STAGE_LINUX"

# 2. Windows package
STAGE_WIN="$DIST/${PKG_NAME}-windows"
mkdir -p "$STAGE_WIN/scripts"
for f in i18n.py daemon_discovery.py audio_capture.py voice_engine.py platform_win.py desktop_app.py; do
  cp -a "$ROOT/scripts/$f" "$STAGE_WIN/scripts/$f"
done
cp -a "$ROOT/install.ps1" "$ROOT/README.md" "$ROOT/LICENSE" "$STAGE_WIN/"

WIN_ZIP="${PKG_NAME}-${VERSION}-windows.zip"
WIN_LATEST="${PKG_NAME}-windows.zip"
python3 - "$DIST/$WIN_ZIP" "$STAGE_WIN" <<'PY'
import os, sys, zipfile
zip_path, src_dir = sys.argv[1], sys.argv[2]
base_parent = os.path.dirname(src_dir)
with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
    for root, _, files in os.walk(src_dir):
        for name in sorted(files):
            full = os.path.join(root, name)
            zf.write(full, os.path.relpath(full, base_parent))
PY
cp -f "$DIST/$WIN_ZIP" "$DIST/$WIN_LATEST"
rm -rf "$STAGE_WIN"

# 3. macOS package (explicitly marked untested)
STAGE_MAC="$DIST/${PKG_NAME}-macos"
mkdir -p "$STAGE_MAC/scripts"
for f in i18n.py daemon_discovery.py audio_capture.py voice_engine.py platform_macos.py desktop_app.py; do
  cp -a "$ROOT/scripts/$f" "$STAGE_MAC/scripts/$f"
done
cp -a "$ROOT/install_macos.sh" "$ROOT/README.md" "$ROOT/LICENSE" "$STAGE_MAC/"

MAC_TAR="${PKG_NAME}-${VERSION}-macos-untested.tar.gz"
MAC_LATEST="${PKG_NAME}-macos-untested.tar.gz"
tar -C "$DIST" -czf "$DIST/$MAC_TAR" "${PKG_NAME}-macos"
cp -f "$DIST/$MAC_TAR" "$DIST/$MAC_LATEST"
rm -rf "$STAGE_MAC"

(cd "$DIST" && sha256sum \
  "$LINUX_TAR" "$LINUX_LATEST" \
  "$WIN_ZIP" "$WIN_LATEST" \
  "$MAC_TAR" "$MAC_LATEST" \
  > SHA256SUMS)

echo "Packaged release artifacts for $VERSION:"
ls -lh "$DIST/$LINUX_TAR" "$DIST/$WIN_ZIP" "$DIST/$MAC_TAR" "$DIST/SHA256SUMS"
cat "$DIST/SHA256SUMS"
