"""macos/import_docs.py — an edited file updates its own record in place (temp DB, invented files)."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "macos"))
import import_docs as m  # noqa: E402

from app.db.connection import get_db_connection  # noqa: E402
from app.db.migrations import init_database  # noqa: E402


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "docs.db")
    init_database(path)
    return path


def _row(db, path):
    with get_db_connection(db) as conn:
        return conn.execute("SELECT id, transcript_text, embedded_at FROM transcriptions "
                            "WHERE file_path = ? AND deleted_at IS NULL", (path,)).fetchall()


def test_edit_updates_same_record(db, tmp_path):
    f = tmp_path / "plan.txt"
    f.write_text("Перша версія плану: запуск у березні.", encoding="utf-8")
    assert m._ingest_one(db, str(f)) == "created"
    (tid, _text, _e), = _row(db, str(f))
    with get_db_connection(db) as conn:
        conn.execute("UPDATE transcriptions SET embedded_at = CURRENT_TIMESTAMP WHERE id = ?", (tid,))
        conn.commit()

    assert m._update_one(db, str(f)) == "unchanged"          # touched, same text

    f.write_text("Друга версія плану: запуск у квітні.", encoding="utf-8")
    assert m._update_one(db, str(f)) == "updated"
    rows = _row(db, str(f))
    assert len(rows) == 1 and rows[0][0] == tid               # same id, no second record
    assert "квітні" in rows[0][1] and rows[0][2] is None       # new text, queued for re-indexing


def test_changed_file_without_own_record_is_ingested(db, tmp_path):
    f = tmp_path / "copy.txt"
    f.write_text("Документ, який раніше був дублікатом.", encoding="utf-8")
    assert m._update_one(db, str(f)) == "created"


def test_is_changed_and_baseline(db, tmp_path):
    assert m.is_changed((100.0, 5), (90.0, -1))
    assert not m.is_changed((91.0, 5), (90.0, -1))
    assert m.is_changed((90.0, 6), (90.0, 5))
    f = tmp_path / "old.txt"
    f.write_text("Старий документ без змін.", encoding="utf-8")
    m._ingest_one(db, str(f))
    seen = m.baseline_seen(db, [str(f)])
    assert seen[str(f)][1] == -1 and not m.is_changed(m._stat(str(f)), seen[str(f)])
