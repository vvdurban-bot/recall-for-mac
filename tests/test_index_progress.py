"""GET /api/memory/index-progress — the sidebar "Smart search" card.

Counts must follow the embed sweeper's work list: live, non-duplicate records with text;
"done" only for vectors of the current model AND version. Temp DB, invented fixtures.
"""
from __future__ import annotations

import pytest
from flask import Flask

from app.blueprints.memory import memory_bp
from app.db.connection import get_db_connection
from app.db.migrations import init_database
from app.services import embed_sweeper, embeddings


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "idx.db")
    init_database(path)
    return path


@pytest.fixture
def client(db, tmp_path, monkeypatch):
    monkeypatch.setenv("RECALL_LOCAL_TRUSTED", "1")
    monkeypatch.setattr(embeddings, "is_available", lambda: True)
    a = Flask(__name__, root_path=str(tmp_path))
    a.config.update(TESTING=True, DATABASE=db)
    a.register_blueprint(memory_bp)
    return a.test_client()


def _add(conn, src, text="текст", embedded=False, model=None, version=None, deleted=False, dup=None):
    conn.execute(
        "INSERT INTO transcriptions (source_type, source_name, transcript_text, embedded_at, "
        "embedding_model, embedding_version, deleted_at, duplicate_of) VALUES (?,?,?,?,?,?,?,?)",
        (src, "x", text, "2026-11-05" if embedded else None,
         model if model is not None else (embeddings.EMBED_MODEL if embedded else None),
         version if version is not None else (embeddings.EMBED_VERSION if embedded else None),
         "2026-11-05" if deleted else None, dup))


def test_counts_match_the_sweeper_work_list(client, db):
    with get_db_connection(db) as conn:
        _add(conn, "email", embedded=True)
        _add(conn, "email")                                   # pending
        _add(conn, "document")                                # pending
        _add(conn, "document", embedded=True, version=-1)     # stale version → pending
        _add(conn, "document", text="")                       # no text → not counted
        _add(conn, "telegram", deleted=True)                  # deleted → not counted
        _add(conn, "telegram", dup=1)                         # duplicate → not counted
        conn.commit()

    d = client.get("/api/memory/index-progress").get_json()
    assert d["success"] and d["available"]
    assert (d["total"], d["done"], d["pending"]) == (4, 1, 3)
    assert d["per_min"] == 0  # fixtures carry a fixed old embedded_at
    by = {s["source"]: (s["done"], s["total"]) for s in d["sources"]}
    assert by == {"email": (1, 2), "document": (0, 2)}
    # The card's "pending" is exactly what the sweeper will pick up.
    assert len(embed_sweeper.pending_ids(db, 0)) == d["pending"]


def test_empty_archive(client):
    d = client.get("/api/memory/index-progress").get_json()
    assert (d["total"], d["done"], d["pending"], d["sources"]) == (0, 0, 0, [])
