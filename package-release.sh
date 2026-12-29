#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
VERSION="${1:-v0.1.0}"
ARCH="$(uname -m)"
DIST="$ROOT/dist"
PKG_NAME="fcitx5-agy-voice"
STAGE="$DIST/$PKG_NAME"
TARBALL="$DIST/${PKG_NAME}-${VERSION}-linux-${ARCH}.tar.gz"
LATEST_TARBALL="$DIST/${PKG_NAME}-linux-${ARCH}.tar.gz"

"$ROOT/build.sh"

rm -rf "$STAGE"
mkdir -p "$STAGE/prebuilt/$ARCH" "$STAGE/src" "$STAGE/scripts"

install -m 755 "$ROOT/build/libagyvoice.so" "$STAGE/prebuilt/$ARCH/libagyvoice.so"
cp -a "$ROOT/src/"* "$STAGE/src/"
cp -a "$ROOT/scripts/"*.py "$ROOT/scripts/agy-voice-ctl" "$STAGE/scripts/"
cp -a "$ROOT/build.sh" "$ROOT/install.sh" "$ROOT/uninstall.sh" \
      "$ROOT/agyvoice.conf.in" "$ROOT/agy-voice-ui.service.in" \
      "$ROOT/README.md" "$ROOT/LICENSE" "$STAGE/"

mkdir -p "$DIST"
tar -C "$DIST" -czf "$TARBALL" "$PKG_NAME"
cp -f "$TARBALL" "$LATEST_TARBALL"
(cd "$DIST" && sha256sum "$(basename "$TARBALL")" "$(basename "$LATEST_TARBALL")" > SHA256SUMS)

echo "Packaged:"
ls -lh "$TARBALL" "$LATEST_TARBALL" "$DIST/SHA256SUMS"
