#!/bin/bash
# Builds Recall.app (native shell + audio helper) and installs it into /Applications.
#   macos/build_app.sh            → build + install to /Applications/Recall.app
#   macos/build_app.sh --no-install → build only (macos/build.noindex/Recall.app; .noindex keeps Spotlight from listing a second Recall)
set -euo pipefail
cd "$(dirname "$0")"
MACOS_DIR="$(pwd)"
PROJECT_DIR="$(cd .. && pwd)"
OUT="$MACOS_DIR/build.noindex/Recall.app"

./build.sh   # recall-audio helper

rm -rf "$OUT"
mkdir -p "$OUT/Contents/MacOS" "$OUT/Contents/Resources"

xcrun swiftc -O -target arm64-apple-macos14.4 \
  -framework AppKit -framework WebKit \
  RecallApp/main.swift -o "$OUT/Contents/MacOS/Recall"

# Icon: static/icon-512.png → Recall.icns
ICONSET="$MACOS_DIR/build.noindex/Recall.iconset"
rm -rf "$ICONSET"; mkdir -p "$ICONSET"
SRC="$PROJECT_DIR/static/icon-512.png"
for s in 16 32 128 256 512; do
  sips -z $s $s "$SRC" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s*2)); [ $d -le 512 ] && sips -z $d $d "$SRC" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
# a sharp 1024 master when there is one (macos/icon-1024.png), else the 512 upscaled
if [ -f "$MACOS_DIR/icon-1024.png" ]; then cp "$MACOS_DIR/icon-1024.png" "$ICONSET/icon_512x512@2x.png"
else cp "$SRC" "$ICONSET/icon_512x512@2x.png"; fi
iconutil -c icns "$ICONSET" -o "$OUT/Contents/Resources/Recall.icns"

PORT="$(grep -E '^FLASK_PORT=' "$PROJECT_DIR/.env" 2>/dev/null | cut -d= -f2 || true)"
PORT="${PORT:-5050}"

cat > "$OUT/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Recall</string>
  <key>CFBundleDisplayName</key><string>Recall</string>
  <key>CFBundleIdentifier</key><string>app.recall.mac</string>
  <key>CFBundleExecutable</key><string>Recall</string>
  <key>CFBundleIconFile</key><string>Recall</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$(grep -m1 -oE '\[[0-9]+\.[0-9]+\.[0-9]+\]' "$PROJECT_DIR/CHANGELOG.md" | tr -d '[]')</string>
  <key>CFBundleVersion</key><string>$(date +%Y%m%d%H%M)</string>
  <key>LSMinimumSystemVersion</key><string>14.4</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Recall records your calls (your microphone) to transcribe them locally.</string>
  <key>NSAudioCaptureUsageDescription</key><string>Recall records the other side of your calls (system audio) to transcribe them locally.</string>
  <key>NSCalendarsFullAccessUsageDescription</key><string>Recall reads your calendar events to name recordings and prepare meeting briefs. Read-only.</string>
  <key>NSCalendarsUsageDescription</key><string>Recall reads your calendar events to name recordings and prepare meeting briefs. Read-only.</string>
  <key>NSAppleEventsUsageDescription</key><string>Recall shows call prompts and confirmation dialogs.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>RecallProjectDir</key><string>$PROJECT_DIR</string>
  <key>RecallPort</key><string>$PORT</string>
</dict>
</plist>
PLIST

xattr -cr "$OUT"
codesign --force --deep --sign - "$OUT" >/dev/null 2>&1 || echo "warning: ad-hoc codesign failed"
echo "built: $OUT"

if [ "${1:-}" != "--no-install" ]; then
  if pgrep -x Recall >/dev/null; then osascript -e 'quit app "Recall"' || true; sleep 2; fi
  rm -rf /Applications/Recall.app
  cp -R "$OUT" /Applications/Recall.app
  echo "installed: /Applications/Recall.app"
fi
