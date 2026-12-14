#!/bin/bash
# Builds "Recall Nightly.app" (background launcher for macos/nightly.sh: new documents + backup) into /Applications.
# Rebuilding changes the ad-hoc signature, so macOS will ask for Desktop / Google Drive access again once.
set -euo pipefail
cd "$(dirname "$0")"
PROJECT_DIR="$(cd .. && pwd)"
OUT="build.noindex/Recall Nightly.app"
rm -rf "$OUT"; mkdir -p "$OUT/Contents/MacOS" "$OUT/Contents/Resources"
xcrun swiftc -O -target arm64-apple-macos14.4 RecallNightlyApp/main.swift -o "$OUT/Contents/MacOS/RecallNightly"
[ -f build.noindex/Recall.app/Contents/Resources/Recall.icns ] && \
  cp build.noindex/Recall.app/Contents/Resources/Recall.icns "$OUT/Contents/Resources/Recall.icns" || true
cat > "$OUT/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Recall Nightly</string>
  <key>CFBundleDisplayName</key><string>Recall Nightly</string>
  <key>CFBundleIdentifier</key><string>app.recall.mac.nightly</string>
  <key>CFBundleExecutable</key><string>RecallNightly</string>
  <key>CFBundleIconFile</key><string>Recall</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>$(date +%Y%m%d%H%M)</string>
  <key>LSMinimumSystemVersion</key><string>14.4</string>
  <key>LSUIElement</key><true/>
  <key>RecallProjectDir</key><string>$PROJECT_DIR</string>
</dict>
</plist>
PLIST
codesign --force --sign - --identifier app.recall.mac.nightly "$OUT"
rm -rf "/Applications/Recall Backup.app"   # old name (2026-11-05)
rm -rf "/Applications/Recall Nightly.app"
cp -R "$OUT" "/Applications/Recall Nightly.app"
echo "Installed /Applications/Recall Nightly.app"
