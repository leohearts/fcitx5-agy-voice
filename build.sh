#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
BUILD="$ROOT/build"
PROTO_GEN="$BUILD/proto"
SYSROOT="$ROOT/.deps/sysroot"
mkdir -p "$BUILD" "$PROTO_GEN"

# Locate Wayland protocol XMLs
WL_PROTO_DIR="${WAYLAND_PROTOCOLS_DIR:-$(pkg-config --variable=pkgdatadir wayland-protocols 2>/dev/null || echo /usr/share/wayland-protocols)}"

find_xml() {
  for candidate in "$@"; do
    if [[ -f "$candidate" ]]; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

IM_XML="$(find_xml \
  "$WL_PROTO_DIR/unstable/input-method/input-method-unstable-v1.xml" \
  "/usr/share/wayland-protocols/unstable/input-method/input-method-unstable-v1.xml")"
VP_XML="$(find_xml \
  "$WL_PROTO_DIR/stable/viewporter/viewporter.xml" \
  "/usr/share/wayland-protocols/stable/viewporter/viewporter.xml")"
FS_XML="$(find_xml \
  "$WL_PROTO_DIR/staging/fractional-scale/fractional-scale-v1.xml" \
  "/usr/share/wayland-protocols/staging/fractional-scale/fractional-scale-v1.xml")"
BG_XML="$(find_xml \
  "$WL_PROTO_DIR/staging/ext-background-effect/ext-background-effect-v1.xml" \
  "/usr/share/wayland-protocols/staging/ext-background-effect/ext-background-effect-v1.xml" || true)"
XDG_XML="$(find_xml \
  "$WL_PROTO_DIR/stable/xdg-shell/xdg-shell.xml" \
  "/usr/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml" || true)"
WLR_LS_XML="$(find_xml \
  "$ROOT/protocols/wlr-layer-shell-unstable-v1.xml" \
  "/usr/share/wlr-protocols/unstable/wlr-layer-shell-unstable-v1.xml" || true)"

gen_proto() {
  local xml="$1" name="$2"
  wayland-scanner client-header "$xml" "$PROTO_GEN/${name}-client-protocol.h"
  wayland-scanner private-code "$xml" "$PROTO_GEN/${name}-protocol.c"
  gcc -O2 -fPIC -c "$PROTO_GEN/${name}-protocol.c" -o "$BUILD/${name}-protocol.o"
}

PROTO_OBJS=()
gen_proto "$IM_XML" "input-method-unstable-v1"
PROTO_OBJS+=("$BUILD/input-method-unstable-v1-protocol.o")
gen_proto "$VP_XML" "viewporter"
PROTO_OBJS+=("$BUILD/viewporter-protocol.o")
gen_proto "$FS_XML" "fractional-scale-v1"
PROTO_OBJS+=("$BUILD/fractional-scale-v1-protocol.o")

EXTRA_DEFS=()
if [[ -n "$BG_XML" ]]; then
  gen_proto "$BG_XML" "ext-background-effect-v1"
  PROTO_OBJS+=("$BUILD/ext-background-effect-v1-protocol.o")
  EXTRA_DEFS+=("-DHAVE_EXT_BACKGROUND_EFFECT")
fi
if [[ -n "$XDG_XML" && -n "$WLR_LS_XML" ]]; then
  gen_proto "$XDG_XML" "xdg-shell"
  PROTO_OBJS+=("$BUILD/xdg-shell-protocol.o")
  gen_proto "$WLR_LS_XML" "wlr-layer-shell-unstable-v1"
  PROTO_OBJS+=("$BUILD/wlr-layer-shell-unstable-v1-protocol.o")
  EXTRA_DEFS+=("-DHAVE_WLR_LAYER_SHELL")
fi

# Resolve Fcitx5 & Pango/Cairo compiler/linker flags (supports system pkg-config or local .deps/sysroot)
FCITX_CFLAGS=()
FCITX_LIBS=()
if pkg-config --exists Fcitx5Core Fcitx5Utils 2>/dev/null; then
  read -ra FCITX_CFLAGS <<< "$(pkg-config --cflags Fcitx5Core Fcitx5Utils)"
  if pkg-config --exists Fcitx5Module 2>/dev/null; then
    read -ra MOD_CFLAGS <<< "$(pkg-config --cflags Fcitx5Module)"
    FCITX_CFLAGS+=("${MOD_CFLAGS[@]}")
  else
    FCITX_CFLAGS+=("-I/usr/include/Fcitx5/Module")
  fi
  read -ra FCITX_LIBS <<< "$(pkg-config --libs Fcitx5Core Fcitx5Utils)"
elif [[ -d "$SYSROOT/usr/include/Fcitx5" ]]; then
  INC="$SYSROOT/usr/include/Fcitx5"
  FCITX_CFLAGS=("-I$INC/Core" "-I$INC/Config" "-I$INC/Utils" "-I$INC/Module")
  FCITX_LIBS=("/usr/lib64/libFcitx5Core.so.7" "/usr/lib64/libFcitx5Utils.so.2")
else
  echo "Error: Fcitx5 development headers not found. Install fcitx5-devel (Fedora) or libfcitx5core-dev (Debian/Ubuntu) or fcitx5 (Arch)." >&2
  exit 1
fi

PANGO_CFLAGS=()
PANGO_LIBS=()
if pkg-config --exists pangocairo cairo wayland-client 2>/dev/null; then
  read -ra PANGO_CFLAGS <<< "$(pkg-config --cflags pangocairo cairo wayland-client)"
  read -ra PANGO_LIBS <<< "$(pkg-config --libs pangocairo cairo wayland-client)"
elif [[ -d "$SYSROOT/usr/include/pango-1.0" ]]; then
  read -ra PANGO_CFLAGS <<< "$(pkg-config --cflags cairo wayland-client glib-2.0 harfbuzz)"
  PANGO_CFLAGS+=("-I$SYSROOT/usr/include/pango-1.0")
  PANGO_LIBS=("/usr/lib64/libpangocairo-1.0.so.0" "/usr/lib64/libpango-1.0.so.0" -lwayland-client -lcairo -lgobject-2.0 -lglib-2.0)
else
  echo "Error: pangocairo/cairo/wayland-client development headers not found." >&2
  exit 1
fi

g++ -std=c++20 -O2 -fPIC -shared \
  "${EXTRA_DEFS[@]}" \
  "${FCITX_CFLAGS[@]}" \
  "${PANGO_CFLAGS[@]}" \
  -I"$PROTO_GEN" \
  "$ROOT/src/agyvoice.cpp" \
  "$ROOT/src/wayland_overlay.cpp" \
  "${PROTO_OBJS[@]}" \
  "${FCITX_LIBS[@]}" \
  "${PANGO_LIBS[@]}" \
  -o "$BUILD/libagyvoice.so"

echo "Built $BUILD/libagyvoice.so"
