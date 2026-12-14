"""TASK_AUTO_APPROVE: extracted tasks land on the Tasks page as `open` without a Yes / No,
through a real `approve` event (undoable); off -> proposals wait as before."""
from __future__ import annotations

import pytest

from app.db.connection import get_db_connection
from app.db.migrations import init_database
from app.services import commitments


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "a.db")
    init_database(path)
    with get_db_connection(path) as conn:
        for tid in (1, 2):
            conn.execute("INSERT INTO transcriptions (id, source_type, source_name) "
                         "VALUES (?, 'recording', 'Дзвінок')", (tid,))
        rows = [(10, 1, "Надіслати звіт Анастасії", "proposed", None),
                (11, 2, "Підписати договір", "proposed", None),
                (12, 1, "Дубль звіту", "proposed", 10),
                (13, 1, "Вже зроблено", "done", None)]
        conn.executemany("INSERT INTO action_items (id, transcription_id, task, status, dup_of, "
                         "for_whom, confidence) VALUES (?,?,?,?,?,'owner',0.9)", rows)
        conn.commit()
    return path


def _status(db):
    with get_db_connection(db) as conn:
        return dict(conn.execute("SELECT id, status FROM action_items").fetchall())


def test_off_by_default(db, monkeypatch):
    monkeypatch.delenv("TASK_AUTO_APPROVE", raising=False)
    assert commitments.auto_approve_proposals(db) == 0
    assert _status(db)[10] == "proposed"


def test_on_approves_only_that_record(db, monkeypatch):
    monkeypatch.setenv("TASK_AUTO_APPROVE", "1")
    assert commitments.auto_approve_proposals(db, transcription_ids=[1]) == 1
    st = _status(db)
    assert st == {10: "open", 11: "proposed", 12: "proposed", 13: "done"}
    with get_db_connection(db) as conn:
        ev = conn.execute("SELECT item_id, action, source, actor FROM action_item_events").fetchall()
        decided = conn.execute("SELECT decided_at FROM action_items WHERE id = 10").fetchone()[0]
    assert [tuple(e) for e in ev] == [(10, "approve", "system", "auto")]
    assert decided


def test_on_all_and_then_done(db, monkeypatch):
    monkeypatch.setenv("TASK_AUTO_APPROVE", "1")
    assert commitments.auto_approve_proposals(db) == 2
    commitments.apply_action(db, 11, "done", source="ui")
    assert _status(db)[11] == "done"
