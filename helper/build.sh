#!/bin/bash
# Build the helper with the system's Swift compiler. It downloads and installs nothing.
#
#   helper/build.sh          build/VoxScribe Calendar Helper.app, signed ad hoc
#   helper/build.sh test     build/helper-tests, and run it (no EventKit, so no permission question)
#
# HELPER_SIGN_IDENTITY names a code signing identity to use instead of an ad hoc signature.
set -euo pipefail
cd "$(dirname "$0")"
command -v swiftc >/dev/null || { echo "swiftc not found: this Mac needs Apple's Command Line Tools" >&2; exit 1; }
mkdir -p build
compile() { swiftc -swift-version 5 -target "$(uname -m)-apple-macos14.0" -warnings-as-errors "$@"; }

if [ "${1:-app}" = test ]; then
  compile Core/*.swift Tests/main.swift -o build/helper-tests
  exec build/helper-tests
fi

app="build/VoxScribe Calendar Helper.app"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS"
cp App/Info.plist "$app/Contents/Info.plist"
compile -O Core/*.swift App/*.swift -framework AppKit -framework EventKit -o "$app/Contents/MacOS/calendar-helper"
codesign --force --sign "${HELPER_SIGN_IDENTITY:--}" "$app"
codesign --verify --strict "$app"
echo "built: helper/$app"
