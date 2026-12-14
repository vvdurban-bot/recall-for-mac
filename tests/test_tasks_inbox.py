"""«Нові задачі» (owner 2026-11-09): new tasks wait for «Додати / Видалити» instead of going
straight to the open list; the sidebar shows how many are waiting."""
import sqlite3

import pytest
from flask import Flask

from app.blueprints.memory import memory_bp
from app.db.migrations import init_database


@pytest.fixture
def client(tmp_path):
    db = str(tmp_path / "tasks.db")
    init_database(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO transcriptions (id, source_type, source_name, created_at) "
                 "VALUES (1, 'telegram', 'чат', '2026-11-09 10:00:00')")
    conn.execute("INSERT INTO transcriptions (id, source_type, source_name, created_at, deleted_at) "
                 "VALUES (2, 'telegram', 'видалений', '2026-11-09 10:00:00', 1)")
    conn.executemany("INSERT INTO action_items (transcription_id, task, status, dup_of) VALUES (?,?,?,?)",
                     [(1, "нова", "proposed", None), (1, "ще нова", "proposed", None),
                      (1, "повтор", "proposed", 1), (2, "з видаленого", "proposed", None),
                      (1, "відкрита", "open", None)])
    conn.commit()
    conn.close()
    app = Flask(__name__)
    app.config["DATABASE"] = db
    app.register_blueprint(memory_bp)
    return app.test_client()


def test_stats_count_the_new_tasks(client):
    assert client.get("/api/memory/stats").get_json()["tasks_new"] == 2


def test_the_new_block_lists_them(client):
    d = client.get("/api/memory/action-items?status=proposed").get_json()
    assert {a["task"] for a in d["action_items"]} == {"нова", "ще нова"}


def test_auto_approve_is_off_by_default(monkeypatch):
    from app.services import commitments
    monkeypatch.delenv("TASK_AUTO_APPROVE", raising=False)
    assert commitments.auto_approve_proposals("/nonexistent.db") == 0


def test_under_me_the_new_ones_are_not_narrowed_by_executor(client, monkeypatch):
    """Owner's view: «Нові» counts the tasks promised to him too — chip = block = sidebar."""
    from app.services import task_proposals
    monkeypatch.setattr(task_proposals, "owner_names", lambda db: ["Вʼячеслав"])
    d = client.get("/api/memory/action-items?status=proposed&owner=me").get_json()
    assert len(d["action_items"]) == 2
    assert d["status_counts"]["proposed"] == 2
    d = client.get("/api/memory/action-items?status=open&owner=me").get_json()
    assert d["status_counts"]["proposed"] == 2 and d["action_items"] == []
