"""GET /api/memory/day — the Home "Today" block. Temp DB, invented fixtures.

Calendar times are stored in UTC and shown in the Mac's local time; a timed event belongs to
the LOCAL day it starts on; the same event from two calendars is shown once; cancelled events
and disabled sources are hidden; Telegram is grouped by chat; letters carry no time.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask

from app.blueprints.memory import memory_bp
from app.db.connection import get_db_connection
from app.db.migrations import init_database

DAY = "2026-03-10"


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "day.db")
    init_database(path)
    return path


@pytest.fixture
def client(db, tmp_path, monkeypatch):
    monkeypatch.setenv("RECALL_LOCAL_TRUSTED", "1")
    a = Flask(__name__, root_path=str(tmp_path))
    a.config.update(TESTING=True, DATABASE=db)
    a.register_blueprint(memory_bp)
    return a.test_client()


def _utc(local_text: str) -> str:
    """A local wall-clock time → the UTC ISO string the calendar sync stores."""
    loc = datetime.fromisoformat(local_text).astimezone()
    return loc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _seed(conn):
    conn.execute("INSERT INTO calendar_sources (id, label, host, enabled) VALUES (1, 'a', 'mac', 1)")
    conn.execute("INSERT INTO calendar_sources (id, label, host, enabled) VALUES (2, 'b', 'mac', 1)")
    conn.execute("INSERT INTO calendar_sources (id, label, host, enabled) VALUES (3, 'off', 'mac', 0)")
    ev = ("INSERT INTO calendar_events (source_id, uid, occurrence_key, start_utc, end_utc, all_day, "
          "title, attendees, status) VALUES (?,?,?,?,?,?,?,?,?)")
    conn.execute(ev, (1, "u1", "k", _utc(f"{DAY}T12:00"), _utc(f"{DAY}T13:00"), 0, "Зустріч команди",
                      '[{"email":"a@x"},{"email":"b@x"}]', "confirmed"))
    conn.execute(ev, (2, "u1", "k", _utc(f"{DAY}T12:00"), _utc(f"{DAY}T13:00"), 0, "Зустріч команди",
                      "[]", "confirmed"))                                    # same event, 2nd calendar
    conn.execute(ev, (1, "u2", "k", _utc(f"{DAY}T09:00"), _utc(f"{DAY}T09:30"), 0, "Скасовано",
                      "[]", "cancelled"))
    conn.execute(ev, (3, "u3", "k", _utc(f"{DAY}T10:00"), _utc(f"{DAY}T11:00"), 0, "Вимкнений календар",
                      "[]", "confirmed"))
    conn.execute(ev, (1, "u4", "k", _utc(f"{DAY}T00:00"), _utc(f"{DAY}T23:59:59"), 1, "Свято",
                      "[]", "confirmed"))
    nxt = (datetime.fromisoformat(DAY) + timedelta(days=1)).date().isoformat()
    conn.execute(ev, (1, "u5", "k", _utc(f"{nxt}T08:00"), _utc(f"{nxt}T09:00"), 0, "Завтра",
                      "[]", "confirmed"))
    tg = ("INSERT INTO transcriptions (source_type, source_name, transcript_text, tg_chat_id, "
          "tg_chat_title, tg_date) VALUES ('telegram', 'x', 'т', ?, ?, ?)")
    for i in range(3):
        conn.execute(tg, (1, "Робочий чат", _utc(f"{DAY}T1{i}:00").replace("Z", "+00:00")))
    conn.execute(tg, (2, "Сімʼя", _utc(f"{DAY}T18:30").replace("Z", "+00:00")))
    conn.execute("INSERT INTO transcriptions (source_type, source_name, transcript_text, meeting_date, "
                 "mail_subject, mail_from) VALUES ('email', 'x', 'л', ?, 'Звіт', 'Олена <o@x>')", (DAY,))


def test_day_overview(client, db):
    with get_db_connection(db) as conn:
        _seed(conn)
        conn.commit()
    d = client.get(f"/api/memory/day?date={DAY}").get_json()
    assert d["success"] and d["date"] == DAY
    assert d["all_day"] == [{"title": "Свято"}]
    assert [(s["time"], s["end"], s["title"], s["people"]) for s in d["schedule"]] == [
        ("12:00", "13:00", "Зустріч команди", 2)]
    assert d["telegram_total"] == 4 and d["telegram_chats"] == 2
    assert [(c["chat"], c["count"], c["last"]) for c in d["telegram"]] == [
        ("Робочий чат", 3, "12:00"), ("Сімʼя", 1, "18:30")]
    assert d["email_total"] == 1 and d["email"][0]["subject"] == "Звіт" and d["email"][0]["from"] == "Олена"


def test_bad_date_falls_back_to_today(client):
    d = client.get("/api/memory/day?date=not-a-date").get_json()
    assert d["date"] == d["today"]
