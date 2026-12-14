"""A huge file must not hold back the short records behind it."""
from __future__ import annotations

import pytest

from app.db.connection import get_db_connection
from app.db.migrations import init_database
from app.services import embed_sweeper as sw


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(sw, "SMALL_CHARS", 100)
    path = str(tmp_path / "sweep.db")
    init_database(path)
    with get_db_connection(path) as conn:
        for tid, size in ((1, 500), (2, 10), (3, 200), (4, 100)):
            conn.execute("INSERT INTO transcriptions (id, source_type, source_name, transcript_text) "
                         "VALUES (?, 'document', 'f', ?)", (tid, "x" * size))
        conn.commit()
    return path


def test_small_records_come_first_and_large_ones_shortest_first(db):
    assert sw.pending_ids(db, 0) == [2, 4]
    assert sw.pending_ids(db, 2) == [4]
    assert sw.pending_large_ids(db) == [3, 1]


def test_sweep_embeds_small_before_large(db, monkeypatch):
    from app.services import embeddings
    seen = []

    def fake(_db, tid):
        seen.append(tid)
        with get_db_connection(_db) as conn:
            conn.execute("UPDATE transcriptions SET embedded_at = '2026-01-01', embedding_model = ?, "
                         "embedding_version = ? WHERE id = ?",
                         (embeddings.EMBED_MODEL, embeddings.EMBED_VERSION, tid))
            conn.commit()
        return {"status": "embedded"}

    monkeypatch.setattr(embeddings, "chunk_and_embed_transcription", fake)
    monkeypatch.setattr(sw, "PAUSE_SECONDS", 0)
    s = sw.EmbedSweeper(db)
    for tid in sw.pending_ids(db, 0) + sw.pending_large_ids(db):
        assert s._embed_one(tid)
    assert seen == [2, 4, 3, 1]
    assert s.done == 4
    assert sw.pending_ids(db, 0) == [] and sw.pending_large_ids(db) == []
