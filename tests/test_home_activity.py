"""GET /api/memory/activity — the Home "Archive by month" chart.

Months come from the event date (COALESCE(meeting_date, created_at)) — the Library period filter's
expression; documents (no event date) are excluded and only counted for the footnote.
Temp DB, invented fixtures.
"""
from __future__ import annotations

from datetime import date

import pytest
from flask import Flask

from app.blueprints.memory import memory_bp
from app.db.connection import get_db_connection
from app.db.migrations import init_database


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "act.db")
    init_database(path)
    return path


@pytest.fixture
def client(db, tmp_path, monkeypatch):
    monkeypatch.setenv("RECALL_LOCAL_TRUSTED", "1")
    a = Flask(__name__, root_path=str(tmp_path))
    a.config.update(TESTING=True, DATABASE=db)
    a.register_blueprint(memory_bp)
    return a.test_client()


def _add(conn, src, meeting_date=None, deleted=False, dup=None):
    conn.execute(
        "INSERT INTO transcriptions (source_type, source_name, transcript_text, meeting_date, "
        "deleted_at, duplicate_of) VALUES (?,?,?,?,?,?)",
        (src, "x", "текст", meeting_date, "2026-01-01" if deleted else None, dup))


def _this_month() -> str:
    return date.today().strftime("%Y-%m")


def test_months_series_and_document_footnote(client, db):
    ym = _this_month()
    with get_db_connection(db) as conn:
        _add(conn, "telegram", f"{ym}-02")
        _add(conn, "telegram", f"{ym}-03")
        _add(conn, "email", f"{ym}-04")
        _add(conn, "email", "2001-01-01")       # outside the window
        _add(conn, "email", f"{ym}-05", deleted=True)
        _add(conn, "telegram", f"{ym}-05", dup=1)
        _add(conn, "youtube", f"{ym}-06")       # folds into "other"
        _add(conn, "document")                  # no event date → footnote only
        _add(conn, "document")
        conn.commit()

    d = client.get("/api/memory/activity?months=12").get_json()
    assert d["success"]
    assert len(d["months"]) == 12 and d["months"][-1]["month"] == ym
    assert d["series"] == ["telegram", "email", "other"]   # recording absent → not a series
    last = d["months"][-1]
    assert (last["telegram"], last["email"], last["other"]) == (2, 1, 1)
    assert all(m["telegram"] == m["email"] == 0 for m in d["months"][:-1])
    assert d["documents_undated"] == 2


def test_months_param_is_clamped(client):
    assert len(client.get("/api/memory/activity?months=999").get_json()["months"]) == 36
    assert len(client.get("/api/memory/activity?months=abc").get_json()["months"]) == 12
