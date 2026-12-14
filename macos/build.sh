#!/bin/bash
# Builds the native macOS helper(s) for Recall. Output: macos/bin/recall-audio
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p bin
xcrun swiftc -O -target arm64-apple-macos14.4 \
  -framework CoreAudio -framework AudioToolbox -framework AVFoundation -framework AppKit -framework EventKit \
  recall-audio/main.swift -o bin/recall-audio
echo "built: $(pwd)/bin/recall-audio"
