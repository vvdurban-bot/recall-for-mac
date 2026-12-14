#!/bin/bash
# Daytime pass of Telegram tasks (owner 2026-11-09: «задачі з'являються тільки вночі»).
# Launched at 13:00 and 18:00 by ~/Library/LaunchAgents/com.recall.tg-tasks-day.plist; the
# night pass stays in nightly.sh. Only threads with new messages are checked: the local 7B
# triage (~5 s a thread), then Claude Haiku on the ones with an agreement (cents a day).
# Skipped while a call is recorded — the copilot uses the same local model.
set -u
cd "$(dirname "$0")/.." || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
LOG="$HOME/Library/Logs/Recall/tg_tasks.log"
mkdir -p "$(dirname "$LOG")"
exec >>"$LOG" 2>&1
ts() { date '+%F %T'; }

if grep -lq '"status": "recording"' recordings/sessions/*/manifest.json 2>/dev/null; then
  echo "[$(ts)] day pass skipped: a call is being recorded"
  exit 0
fi
LOCK="/tmp/recall-tg-tasks.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "[$(ts)] day pass skipped: another pass is running"
  exit 0
fi
trap 'rmdir "$LOCK"' EXIT

echo "[$(ts)] === day: Telegram tasks ==="
curl -s -m 5 http://127.0.0.1:11434/api/version >/dev/null \
  || { brew services start ollama >/dev/null 2>&1; sleep 15; }
# triage prints «n/total» progress with carriage returns: keep the log readable
.venv/bin/python -m app.services.tg_tasks triage 2>&1 | tr '\r' '\n' | grep -vE '^ *[0-9]+/[0-9]+ *$' \
  || echo "triage exited $?"
.venv/bin/python -m app.services.tg_tasks extract 2>&1 | grep -v "HTTP Request" || echo "extract exited $?"
echo "[$(ts)] day pass finished"
