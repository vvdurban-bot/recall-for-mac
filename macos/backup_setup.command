#!/bin/bash
# Recall — one-time setup of the nightly encrypted backup to Google Drive.
# 1) finds the Google Drive for Mac folder (install Google Drive for Mac and sign in first);
# 2) creates a random backup password, stores it in the Keychain and shows it ONCE so you can
#    save it (without it the backup cannot be restored on another Mac);
# 3) creates the encrypted repository, runs the first backup, schedules it every night at 03:30.
cd "$(dirname "$0")/.." || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
pause() { read -r -p "Press Enter to close"; }

echo "== Step 1/4: Google Drive =="
# The repository is a plain folder inside Google Drive for Mac: restic writes local files and
# Google's own client uploads them (rclone's shared Google client hits request quotas).
REPO=$(ls -d "$HOME"/Library/CloudStorage/GoogleDrive-*/*/RecallBackup 2>/dev/null | head -1)
if [ -z "$REPO" ]; then
  MYDRIVE=""
  for d in "$HOME"/Library/CloudStorage/GoogleDrive-*/*/; do
    case "$(basename "$d")" in "My Drive"|"Мій диск"|"Мой диск") MYDRIVE="${d%/}"; break;; esac
  done
  [ -n "$MYDRIVE" ] || MYDRIVE=$(ls -d "$HOME"/Library/CloudStorage/GoogleDrive-*/*/ 2>/dev/null | head -1 | sed 's:/$::')
  if [ -z "$MYDRIVE" ]; then
    osascript -e 'display alert "Recall" message "Google Drive for Mac was not found. Install it (google.com/drive/download), sign in, then run this again."'
    pause; exit 1
  fi
  REPO="$MYDRIVE/RecallBackup"
  mkdir -p "$REPO" || { echo "Could not create $REPO"; pause; exit 1; }
fi
echo "Backup folder: $REPO"

echo "== Step 2/4: backup password =="
if ! security find-generic-password -s recall-backup -a recall -w >/dev/null 2>&1; then
  PASS=$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-28)
  security add-generic-password -s recall-backup -a recall -l "Recall backup (restic)" -w "$PASS" -U \
    || { echo "Could not save the password to the Keychain."; pause; exit 1; }
  ANS=$(osascript -e "button returned of (display dialog \"Your Recall backup password (also saved in this Mac's Keychain as «Recall backup»):\n\n$PASS\n\nSave it in the Passwords app or write it down. Without it the backup cannot be restored on another Mac.\" with title \"Recall — backup password\" buttons {\"Copy\", \"I saved it\"} default button \"Copy\")" 2>/dev/null)
  if [ "$ANS" = "Copy" ]; then
    printf "%s" "$PASS" | pbcopy
    osascript -e 'display dialog "Copied. Paste it into the Passwords app (or Notes), then press OK." with title "Recall" buttons {"OK"} default button "OK"' >/dev/null 2>&1
    printf "" | pbcopy
  fi
  unset PASS
fi
RESTIC_PASSWORD=$(security find-generic-password -s recall-backup -a recall -w)
export RESTIC_PASSWORD
export RESTIC_REPOSITORY="$REPO"

echo "== Step 3/4: encrypted repository =="
if ! restic cat config >/dev/null 2>&1; then
  restic init || { echo "Could not create the backup repository."; pause; exit 1; }
fi

echo "== Step 4/4: nightly schedule + first backup =="
PLIST="$HOME/Library/LaunchAgents/com.recall.backup.plist"
cat >"$PLIST" <<EOF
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
EOF
launchctl bootout "gui/$(id -u)/com.recall.backup" 2>/dev/null
launchctl bootstrap "gui/$(id -u)" "$PLIST" || echo "warning: could not schedule (will still work manually)"

echo "First backup (about 8 GB — may take an hour or more; you can close this window, it continues in the log)…"
nohup /bin/bash macos/backup.sh >/dev/null 2>&1 &
osascript -e 'display notification "Backup is set up. The first copy is uploading now; then every night at 03:30." with title "Recall"'
echo "Done. Progress: ~/Library/Logs/Recall/backup.log"
pause
