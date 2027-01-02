#!/usr/bin/env bash
# Build the Palantirmk Windows client installer (offline, no internet needed on the target PC).
#
# Usage:
#   installer/client/build-client.sh [version]
#
# Needs:
#   - .NET 10 SDK (dotnet in PATH or in C:\Users\<user>\.dotnet)
#   - Inno Setup 6 (ISCC.exe; default path is the per-user install from winget)
#   - WebView2 NuGet package is restored by dotnet publish on the build computer
#
# Result:
#   installer/client/dist/PalantirmkClient-Setup-<version>.exe

set -euo pipefail
IFS=$'\n\t'

log() { printf 'build-client: %s\n' "$*"; }
die() { printf 'build-client: ERROR: %s\n' "$*" >&2; exit 1; }

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
VERSION="${1:-0.1.0}"
[[ "$VERSION" =~ ^[A-Za-z0-9._-]+$ ]] || die "the version may contain only letters, digits, dot, dash and underscore"

PROJECT="$ROOT/desktop/Palantirmk.Client/Palantirmk.Client.csproj"
PUBLISH="$ROOT/desktop/Palantirmk.Client/bin/publish"

DOTNET_BIN="${DOTNET:-dotnet}"
if ! command -v "$DOTNET_BIN" >/dev/null 2>&1; then
  if [ -x "$HOME/.dotnet/dotnet" ]; then
    DOTNET_BIN="$HOME/.dotnet/dotnet"
  elif [ -x "$HOME/.dotnet/dotnet.exe" ]; then
    DOTNET_BIN="$HOME/.dotnet/dotnet.exe"
  else
    die "dotnet SDK not found; install .NET 10 SDK"
  fi
fi

PROJECT_ARG="$PROJECT"
PUBLISH_ARG="$PUBLISH"
if command -v cygpath >/dev/null 2>&1; then
  PROJECT_ARG="$(cygpath -m "$PROJECT")"
  PUBLISH_ARG="$(cygpath -m "$PUBLISH")"
fi

log "publishing client $VERSION (self-contained win-x64)"
# A run of the published app creates a WebView2 profile folder next to the exe;
# a clean publish folder keeps that profile and old files out of the installer.
rm -rf "$PUBLISH"
"$DOTNET_BIN" publish "$PROJECT_ARG" -c Release -r win-x64 --self-contained true \
  -p:PublishSingleFile=true -p:EnableCompressionInSingleFile=true \
  -p:Version="$VERSION" -o "$PUBLISH_ARG"

ISCC_BIN="${ISCC:-}"
if [ -z "$ISCC_BIN" ]; then
  for candidate in \
    "$LOCALAPPDATA/Programs/Inno Setup 6/ISCC.exe" \
    "/c/Program Files (x86)/Inno Setup 6/ISCC.exe" \
    "/c/Program Files/Inno Setup 6/ISCC.exe"; do
    if [ -x "$candidate" ]; then
      ISCC_BIN="$candidate"
      break
    fi
  done
fi
[ -n "$ISCC_BIN" ] && [ -x "$ISCC_BIN" ] || die "ISCC.exe (Inno Setup 6) not found; set ISCC to its path"
[ -f "$PUBLISH/Palantirmk.Client.exe" ] || die "publish did not produce Palantirmk.Client.exe"

ISS="$HERE/Palantirmk.Client.iss"
if command -v cygpath >/dev/null 2>&1; then
  ISS="$(cygpath -w "$ISS")"
fi

log "building installer with ISCC"
# Git Bash would rewrite /DMyAppVersion=... into a Windows path. Switch that off for
# this command only: the other commands rely on it or use cygpath above.
MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' \
  "$ISCC_BIN" "/DMyAppVersion=$VERSION" "$ISS" >/tmp/palantirmk-iscc.log 2>&1 || {
  tail -n 30 /tmp/palantirmk-iscc.log >&2
  die "ISCC failed"
}
tail -n 3 /tmp/palantirmk-iscc.log

OUT="$HERE/dist/PalantirmkClient-Setup-$VERSION.exe"
[ -f "$OUT" ] || die "installer not found at $OUT"
log "installer is ready: $OUT ($(du -h "$OUT" | cut -f1))"
