"""«Сьогодні» on the task dashboard: the tasks whose deadline is today (owner 2026-11-09)."""
import sqlite3
from datetime import date, timedelta

import pytest
from flask import Flask

from app.blueprints.memory import memory_bp
from app.db.migrations import init_database


@pytest.fixture
def client(tmp_path):
    db = str(tmp_path / "tasks.db")
    init_database(db)
    today = date.today()
    conn = sqlite3.connect(db)
    # the record is old: «today» must follow the deadline, not the record's date
    conn.execute("INSERT INTO transcriptions (id, source_type, source_name, meeting_date, created_at) "
                 "VALUES (1, 'recording', 'Зустріч', '2026-01-10', '2026-01-10 10:00:00')")
    conn.executemany(
        "INSERT INTO action_items (transcription_id, task, due_date, status) VALUES (1, ?, ?, 'open')",
        [("Сьогодні", today.isoformat()),
         ("Вчора", (today - timedelta(days=1)).isoformat()),
         ("Завтра", (today + timedelta(days=1)).isoformat()),
         ("Без дати", None)])
    conn.commit()
    conn.close()
    app = Flask(__name__)
    app.config["DATABASE"] = db
    app.register_blueprint(memory_bp)
    return app.test_client()


def test_today_lists_only_tasks_due_today(client):
    d = client.get("/api/memory/action-items?period=today").get_json()
    assert [a["task"] for a in d["action_items"]] == ["Сьогодні"]
    assert d["windows"]["all"] == 1 and d["windows"]["soon"] == 1
    assert d["windows"]["overdue"] == 0 and d["windows"]["no_date"] == 0


def test_without_today_everything_is_there(client):
    d = client.get("/api/memory/action-items").get_json()
    assert len(d["action_items"]) == 4
