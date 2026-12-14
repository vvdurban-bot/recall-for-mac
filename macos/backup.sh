#!/bin/bash
# Recall — nightly encrypted backup to Google Drive (macOS version of scripts/backup.ps1).
#
# 1) consistent snapshot of the SQLite DB (VACUUM INTO → db_backups/whisper_history.snapshot.db);
# 2) restic backup (encrypted, deduplicated) into the Google Drive for Mac folder RecallBackup;
# 3) rotation: 7 daily, 8 weekly, 12 monthly snapshots; prune (slow on Drive) only on Sundays.
#
# The repository password lives in the macOS Keychain (service "recall-backup").
# Set up once with macos/backup_setup.command; run by launchd (com.recall.backup) every night.
# Manual run:  ~/Recall/macos/backup.sh
set -u
cd "$(dirname "$0")/.." || exit 1
ROOT=$(pwd)
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
LOG_DIR="$HOME/Library/Logs/Recall"
mkdir -p "$LOG_DIR" db_backups
LOG="$LOG_DIR/backup.log"
exec >>"$LOG" 2>&1

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }
fail() {
  log "FAILED: $*"
  osascript -e "display notification \"Backup failed: $*. See ~/Library/Logs/Recall/backup.log\" with title \"Recall\"" 2>/dev/null
  exit 1
}

log "=== Recall backup started ==="
RESTIC_PASSWORD=$(security find-generic-password -s recall-backup -a recall -w 2>/dev/null) \
  || fail "no backup password in Keychain (run macos/backup_setup.command)"
export RESTIC_PASSWORD
# The repository lives in the Google Drive for Mac folder (streaming mode): restic writes local
# files, Google's own client uploads them. (Was rclone:gdrive:RecallBackup — rclone's shared Google
# client hit "Quota exceeded … Requests per minute" for everyone on 2026-11-05.)
REPO=$(ls -d "$HOME"/Library/CloudStorage/GoogleDrive-*/*/RecallBackup 2>/dev/null | head -1)
if [ -z "$REPO" ]; then
  open -g -a "Google Drive" 2>/dev/null   # after a reboot Drive may still be starting
  sleep 60
  REPO=$(ls -d "$HOME"/Library/CloudStorage/GoogleDrive-*/*/RecallBackup 2>/dev/null | head -1)
fi
[ -n "$REPO" ] || fail "Google Drive folder RecallBackup not found (is Google Drive for Mac running and signed in?)"
export RESTIC_REPOSITORY="$REPO"
log "repository: $REPO"

# 1) DB snapshot — safe while Recall is running (SQLite reads a consistent view).
SNAP="db_backups/whisper_history.snapshot.db"
rm -f "$SNAP.tmp"
.venv/bin/python - "$SNAP.tmp" <<'EOF' || fail "database snapshot"
import sqlite3, sys
c = sqlite3.connect("whisper_history.db", timeout=60)
c.execute("VACUUM INTO ?", (sys.argv[1],))
c.close()
EOF
mv -f "$SNAP.tmp" "$SNAP"
log "db snapshot: $(du -h "$SNAP" | cut -f1)"

# 2) Back up what cannot be re-created. Code is in git; models re-download; the imported
#    Desktop documents stay in their folders (Recall keeps their text in the DB snapshot).
PATHS=""
for p in db_backups .env telegram.session telegram_media documents recordings uploads memory pipes data \
         telegram_backfill_queue.json telegram_catchup.json telegram_deadletter.jsonl; do
  [ -e "$p" ] && PATHS="$PATHS $p"
done
ok=""
for attempt in 1 2 3; do
  # shellcheck disable=SC2086
  if restic backup $PATHS --tag nightly --host recall-mac \
       --exclude '*.tmp' --exclude '__pycache__'; then
    ok=1; break
  fi
  log "backup attempt $attempt failed — waiting 10 min, then resuming"
  restic unlock 2>/dev/null
  sleep 600
done
[ -n "$ok" ] || fail "restic backup (3 attempts)"

# 3) Rotation.
if [ "$(date +%u)" = "7" ]; then
  restic forget --host recall-mac --keep-daily 7 --keep-weekly 8 --keep-monthly 12 --prune || log "warning: prune failed"
else
  restic forget --host recall-mac --keep-daily 7 --keep-weekly 8 --keep-monthly 12 || log "warning: forget failed"
fi
log "=== backup finished OK ==="
