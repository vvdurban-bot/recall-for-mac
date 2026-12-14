#!/bin/bash
# Recall — Telegram delivery bot (briefs, digests, reminders), macOS.
# 1) asks for the @BotFather token in a hidden Mac dialog and checks it (getMe);
# 2) waits until you press START in the bot, takes your chat id from that message;
# 3) saves TELEGRAM_BOT_TOKEN / TELEGRAM_BOT_CHAT_ID to .env, sends a test message, restarts Recall.
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python

RAW=$(osascript -e 'text returned of (display dialog "Paste the bot token from @BotFather (looks like 123456789:AA...):" default answer "" with hidden answer with title "Recall — Telegram bot" buttons {"Cancel", "OK"} default button "OK")' 2>/dev/null) || exit 1
TOKEN=$(echo "$RAW" | grep -oE '[0-9]{6,}:[A-Za-z0-9_-]{30,}' | head -1)
if [ -z "$TOKEN" ]; then
  osascript -e 'display alert "Recall" message "That does not look like a bot token. Copy it again in @BotFather and re-run this file."'
  exit 1
fi

echo "== Checking the bot =="
BOT_TOKEN="$TOKEN" "$PY" - <<'EOF'
import json, os, sys, time, urllib.request, urllib.parse
tok = os.environ["BOT_TOKEN"]
def call(method, **params):
    data = urllib.parse.urlencode(params).encode() if params else None
    with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/{method}", data=data, timeout=40) as r:
        return json.load(r)
try:
    me = call("getMe")["result"]
except Exception as e:
    print("Bot token rejected:", type(e).__name__, getattr(e, "code", ""),
          "| bot id", tok.split(":")[0], "| secret part length", len(tok.split(":")[1]))
    sys.exit(2)
print("Bot OK: @" + me["username"])
os.system(f"open 'https://t.me/{me['username']}'")
os.system("""osascript -e 'display notification "Telegram opened the bot: press START (or send /start)" with title "Recall"'""")
print("Waiting for you to press START in the bot (up to 3 minutes)…")
deadline = time.time() + 180
offset = 0
while time.time() < deadline:
    try:
        upd = call("getUpdates", offset=offset, timeout=25,
                   allowed_updates=json.dumps(["message"]))["result"]
    except Exception:
        time.sleep(3); continue
    for u in upd:
        offset = u["update_id"] + 1
        chat = (u.get("message") or {}).get("chat") or {}
        if chat.get("type") == "private":
            name = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
            print("Got your chat:", name)
            call("getUpdates", offset=offset)  # acknowledge
            from app.core import env_file
            env_file.set_env_var("TELEGRAM_BOT_TOKEN", tok)
            env_file.set_env_var("TELEGRAM_BOT_CHAT_ID", str(chat["id"]))
            call("sendMessage", chat_id=chat["id"],
                 text="✅ Recall підключено. Сюди будуть приходити брифи, дайджести й нагадування.")
            sys.exit(0)
print("No START received in 3 minutes."); sys.exit(3)
EOF
rc=$?
if [ $rc -eq 2 ]; then
  osascript -e 'display alert "Recall" message "Telegram rejected this bot token. Copy it again in @BotFather and re-run this file."'; read -r -p "Press Enter to close"; exit 1
elif [ $rc -eq 3 ]; then
  osascript -e 'display alert "Recall" message "Did not see START in the bot. Re-run this file and press START in the bot chat."'; exit 1
elif [ $rc -ne 0 ]; then
  echo "Setup failed (rc=$rc)"; read -r -p "Press Enter to close"; exit 1
fi

echo "Restarting Recall…"
osascript -e 'quit app "Recall"' 2>/dev/null
sleep 6
open -a /Applications/Recall.app
echo "Done. You can close this window."
