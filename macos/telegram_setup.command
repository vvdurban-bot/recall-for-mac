#!/bin/bash
# Recall — connect your Telegram account (macOS).
# 1) asks for api_id / api_hash (from https://my.telegram.org/apps) in a Mac dialog → .env
# 2) shows a QR code: scan it with Telegram on your phone (Settings → Devices → Link Desktop Device)
# 3) restarts Recall so the Telegram listener starts.
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python

ask() {  # ask "prompt" hidden(0/1)
  local hidden=""
  [ "$2" = "1" ] && hidden="with hidden answer"
  osascript -e "text returned of (display dialog \"$1\" default answer \"\" $hidden with title \"Recall — Telegram\" buttons {\"Cancel\", \"OK\"} default button \"OK\")" 2>/dev/null
}

echo "== Recall: connecting Telegram =="
CUR_ID=$(grep -E '^TELEGRAM_API_ID=' .env | cut -d= -f2)
if [ -z "$CUR_ID" ] || [ "$CUR_ID" = "0" ]; then
  API_ID=$(ask "Paste api_id (a number) from my.telegram.org → API development tools:" 0) || exit 1
  API_HASH=$(ask "Paste api_hash (32 characters) from the same page:" 1) || exit 1
  API_ID=$(echo "$API_ID" | tr -dc '0-9')
  API_HASH=$(echo "$API_HASH" | tr -d '[:space:]')
  if [ -z "$API_ID" ] || [ ${#API_HASH} -lt 20 ]; then
    osascript -e 'display alert "Recall — Telegram" message "api_id or api_hash looks wrong. Run this again."'
    exit 1
  fi
  "$PY" -c "
import sys
from app.core import env_file
env_file.set_env_var('TELEGRAM_API_ID', sys.argv[1])
env_file.set_env_var('TELEGRAM_API_HASH', sys.argv[2])
" "$API_ID" "$API_HASH" || exit 1
  echo "Keys saved to .env"
else
  echo "Keys already in .env (api_id=$CUR_ID)"
fi

echo
echo "A QR code will open. On your phone: Telegram → Settings → Devices → Link Desktop Device → scan it."
echo "If you have a Telegram cloud password (2FA), type it here when asked."
echo
"$PY" telegram_login.py || { echo "Login failed — run this file again."; read -r -p "Press Enter to close"; exit 1; }
rm -f telegram_qr.png

echo
echo "Restarting Recall…"
osascript -e 'quit app "Recall"' 2>/dev/null
sleep 4
open -a /Applications/Recall.app
echo "Done. You can close this window."
