"""One-time bulk Telegram import (macOS setup helper).

Picks every personal chat (not bots, not deleted accounts) and every group whose last message is
within the window, asks the owner ONCE in a native Recall dialog, then enables those chats and
queues a date-based backfill for each (the listener runs them one at a time).

    .venv/bin/python macos/tg_bulk_import.py [--days 365] [--dry-run]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from telegram_common import CONTROL_TOKEN_HEADER, control_token  # noqa: E402

LISTENER = "http://127.0.0.1:5051"
RECALL = "http://127.0.0.1:5050"


def call(url: str, body=None, method=None, headers=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--resume", action="store_true",
                    help="re-queue the chats already enabled (after a restart); no new chats, no dialog")
    args = ap.parse_args()

    tok = {CONTROL_TOKEN_HEADER: control_token()}
    dialogs = call(LISTENER + "/dialogs", headers=tok, timeout=300)["dialogs"]
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=args.days)

    if args.resume:
        import sqlite3
        con = sqlite3.connect(os.path.join(ROOT, "whisper_history.db"))
        enabled = {r[0] for r in con.execute("SELECT chat_id FROM tg_monitored_chats WHERE enabled = 1")}
        con.close()
        tok = {CONTROL_TOKEN_HEADER: control_token()}
        for cid in sorted(enabled, key=lambda c: next((i for i, d in enumerate(dialogs) if d["id"] == c), 10**6)):
            call(LISTENER + "/backfill", {"chat_id": cid, "since_days": args.days}, headers=tok)
        print(f"Re-queued {len(enabled)} enabled chats.")
        return 0

    picked = []
    for d in dialogs:
        t = d.get("type")
        if t not in ("user", "group", "chat"):
            continue  # channels: broadcasts, not the owner's own correspondence
        if d.get("id") == 777000:  # the Telegram service chat: login codes only
            continue
        if t == "user" and (d.get("bot") or d.get("deleted")):
            continue
        last = d.get("last_message_date")
        if not last or dt.datetime.fromisoformat(last) < since:
            continue
        picked.append(d)

    n_users = sum(1 for d in picked if d["type"] == "user")
    n_groups = len(picked) - n_users
    print(f"dialogs={len(dialogs)} picked={len(picked)} (personal={n_users}, groups={n_groups})")
    if args.dry_run:
        for d in picked[:40]:
            print(" ", d["type"], d.get("last_message_date", "")[:10], d.get("title"))
        return 0

    from app.services import mac_ui
    answer = mac_ui.ask_yes_no(
        "Recall — Telegram import",
        f"Load the last {args.days} days of Telegram into Recall?\n\n"
        f"{n_users} personal chats and {n_groups} groups (channels and bots are skipped).\n"
        "Messages stay on this Mac. Voice messages are transcribed locally; no Claude cost.",
        timeout_s=300)
    if answer != mac_ui.IDYES:
        print("Cancelled by the owner.")
        return 1

    for i, d in enumerate(picked, 1):
        call(RECALL + "/api/telegram/chats", {
            "chat_id": d["id"], "title": d.get("title"), "username": d.get("username"),
            "chat_type": d.get("type"), "enabled": True,
        }, headers={"X-Recall-Actor": "ui"})
        call(LISTENER + "/backfill", {"chat_id": d["id"], "since_days": args.days}, headers=tok)
        if i % 50 == 0:
            print(f"  queued {i}/{len(picked)}")
    print(f"Queued {len(picked)} chats. The listener loads them one by one.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
