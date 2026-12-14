#!/bin/bash
# Recall — install the background schedules (launchd) for THIS Mac and THIS project folder.
#   autostart       open Recall at login
#   backup          03:30 nightly: new documents, Telegram tasks, task dedup, encrypted backup
#                   (runs "Recall Nightly.app" → macos/nightly.sh; build it first: macos/build_nightly_app.sh)
#   tg-tasks-day    13:00 and 18:00: tasks from Telegram (macos/tg_tasks_day.sh)
# Usage: macos/install_schedules.sh            → install / refresh all three
#        macos/install_schedules.sh --remove   → remove them
set -euo pipefail
cd "$(dirname "$0")/.."
PROJECT_DIR="$(pwd)"
LA="$HOME/Library/LaunchAgents"
mkdir -p "$LA" "$HOME/Library/Logs/Recall"
LABELS="com.recall.autostart com.recall.backup com.recall.tg-tasks-day"

unload() { launchctl bootout "gui/$(id -u)/$1" 2>/dev/null || true; }

if [ "${1:-}" = "--remove" ]; then
  for l in $LABELS; do unload "$l"; rm -f "$LA/$l.plist"; done
  echo "Removed: $LABELS"; exit 0
fi

cat > "$LA/com.recall.autostart.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.recall.autostart</string>
  <!-- Opens Recall.app at login (via LaunchServices, so macOS privacy prompts still name «Recall»). -->
  <key>ProgramArguments</key>
  <array><string>/usr/bin/open</string><string>-g</string><string>-a</string><string>/Applications/Recall.app</string></array>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
PLIST

cat > "$LA/com.recall.backup.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.recall.backup</string>
  <key>ProgramArguments</key><array><string>/usr/bin/open</string><string>-W</string><string>-g</string><string>-a</string><string>/Applications/Recall Nightly.app</string></array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>3</integer><key>Minute</key><integer>30</integer></dict>
  <key>LowPriorityIO</key><true/>
  <key>Nice</key><integer>10</integer>
</dict>
</plist>
PLIST

cat > "$LA/com.recall.tg-tasks-day.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.recall.tg-tasks-day</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$PROJECT_DIR/macos/tg_tasks_day.sh</string></array>
  <key>StartCalendarInterval</key><array>
    <dict><key>Hour</key><integer>13</integer><key>Minute</key><integer>0</integer></dict>
    <dict><key>Hour</key><integer>18</integer><key>Minute</key><integer>0</integer></dict>
  </array>
  <key>LowPriorityIO</key><true/>
  <key>Nice</key><integer>10</integer>
</dict>
</plist>
PLIST

for l in $LABELS; do
  plutil -lint "$LA/$l.plist" >/dev/null
  unload "$l"
  # autostart has RunAtLoad: loading it now would open Recall — fine, that is what it does at login
  launchctl bootstrap "gui/$(id -u)" "$LA/$l.plist"
done
[ -d "/Applications/Recall Nightly.app" ] || echo "Note: /Applications/Recall Nightly.app is missing — run macos/build_nightly_app.sh, or the 03:30 job will not start."
echo "Installed: $LABELS (project: $PROJECT_DIR)"
