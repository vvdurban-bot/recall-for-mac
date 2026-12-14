#!/bin/bash
# Recall — nightly jobs, run by "Recall Nightly.app" (launchd com.recall.backup, 03:30):
#   1) add NEW documents and re-read EDITED ones from the folders set in .env (RECALL_IMPORT_*)
#      (an edited file updates its existing record in place — see macos/import_docs.py);
#   2) new tasks from Telegram: the local model re-reads threads that grew, Claude Haiku extracts
#      tasks from the ones with an agreement (owner 2026-11-08, a few cents a night);
#   3) task owners + dedup; 4) encrypted backup (backup.sh) — last, so the snapshot has it all.
# Why an app: macOS (TCC) blocks a plain launchd script from ~/Desktop and the Google Drive folder.
set -u
cd "$(dirname "$0")/.." || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
LOG_DIR="$HOME/Library/Logs/Recall"; mkdir -p "$LOG_DIR"
ILOG="$LOG_DIR/import_docs.log"

# Folders to watch come from .env (each person has their own):
#   RECALL_IMPORT_DIRS   — folders imported with their subfolders, separated by «:»
#   RECALL_IMPORT_LOOSE  — one folder whose top-level files only are imported (e.g. ~/Desktop)
# Both empty → this step is skipped.
envval() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- | sed -e "s/^['\"]//" -e "s/['\"]$//"; }
IMPORT_DIRS=()
IFS=':' read -r -a _dirs <<<"$(envval RECALL_IMPORT_DIRS)"
for d in ${_dirs[@]+"${_dirs[@]}"}; do [ -n "$d" ] && IMPORT_DIRS+=("${d/#\~/$HOME}"); done
LOOSE="$(envval RECALL_IMPORT_LOOSE)"; LOOSE="${LOOSE/#\~/$HOME}"
{
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] === nightly: new documents ==="
  if [ ${#IMPORT_DIRS[@]} -eq 0 ] && [ -z "$LOOSE" ]; then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] no folders set (RECALL_IMPORT_DIRS / RECALL_IMPORT_LOOSE in .env) — skipped"
  elif [ -r "$HOME/Desktop" ] && ls "$HOME/Desktop" >/dev/null 2>&1; then
    .venv/bin/python macos/import_docs.py --workers 2 --timeout 1200 ${LOOSE:+--loose "$LOOSE"} \
      ${IMPORT_DIRS[@]+"${IMPORT_DIRS[@]}"} \
      || echo "[$(date '+%Y-%m-%d %H:%M:%S')] import_docs failed (exit $?)"
  else
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] no access to ~/Desktop (allow it for Recall Nightly in System Settings → Privacy → Files and Folders)"
    osascript -e 'display notification "No access to Desktop: new documents were not added. System Settings → Privacy → Files and Folders → Recall Nightly." with title "Recall"' 2>/dev/null
  fi
} >>"$ILOG" 2>&1

# New and grown Telegram threads -> tasks. Triage is local (Ollama, $0); without Ollama it is
# skipped and the threads wait for the next night. Extraction needs only the Claude key.
{
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] === nightly: Telegram tasks ==="
  curl -s -m 5 http://127.0.0.1:11434/api/version >/dev/null \
    || { brew services start ollama >/dev/null 2>&1; sleep 15; }
  .venv/bin/python -m app.services.tg_tasks triage || echo "triage exited $?"
  .venv/bin/python -m app.services.tg_tasks extract || echo "extract exited $?"
  .venv/bin/python -m app.services.tg_tasks stats | tr -d '\n' ; echo
} >>"$LOG_DIR/tg_tasks.log" 2>&1

# The same task from several letters / chats -> one row on the Tasks page (dup_of).
{
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] === nightly: task dedup ==="
  .venv/bin/python -m app.services.commitments owners || echo "owners failed (exit $?)"
  .venv/bin/python -m app.services.commitments dedup || echo "dedup failed (exit $?)"
  # the same task worded differently (another language, more detail): embeddings + Claude verdict
  .venv/bin/python -m app.services.task_semantic_dedup || echo "semantic dedup failed (exit $?)"
} >>"$LOG_DIR/tasks.log" 2>&1

exec /bin/bash macos/backup.sh "$@"
