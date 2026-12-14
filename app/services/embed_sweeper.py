"""Embed sweeper: a background thread that embeds every record still missing vectors.

Why: ingest paths queue embed jobs in the in-memory job queue (mail_embed, tg_embed,
enrichment). A server restart drops whatever was still queued, so on a laptop that restarts
Recall a few times a day thousands of e-mails stayed searchable by keyword only. Bulk imports
that skip the Claude card (macos/import_docs.py) rely on this sweeper for their vectors.

Embed-only and local: it never calls Claude. It walks ids in order, one at a time, with a short
pause between records so live requests keep the GPU/CPU. ``EMBED_SWEEP_ENABLED=0`` turns it off.
"""
from __future__ import annotations

import logging
import os
import threading
import time

from app.db.connection import get_db_connection

logger = logging.getLogger(__name__)

IDLE_SECONDS = 300      # nothing to do → look again in 5 min
BATCH = 200             # ids fetched per DB query
PAUSE_SECONDS = 0.05    # between records
SMALL_CHARS = 100_000   # larger records wait until the small ones are done


def _pending_where(extra: str) -> str:
    return ("SELECT id FROM transcriptions WHERE deleted_at IS NULL "
            "AND duplicate_of IS NULL AND COALESCE(transcript_text, polished_text, '') != '' "
            "AND (embedded_at IS NULL OR embedding_model IS NULL OR embedding_model != ? "
            "OR embedding_version IS NULL OR embedding_version != ?) " + extra)


def pending_ids(db_path: str, after_id: int, limit: int = BATCH) -> list[int]:
    """The next small records. One huge file takes the GPU for an hour, so it must not
    hold back the thousands of short records behind it."""
    from app.services import embeddings
    sql = _pending_where("AND id > ? AND length(COALESCE(transcript_text, polished_text, '')) <= ? "
                         "ORDER BY id LIMIT ?")
    with get_db_connection(db_path) as conn:
        rows = conn.execute(sql, (embeddings.EMBED_MODEL, embeddings.EMBED_VERSION,
                                  after_id, SMALL_CHARS, limit)).fetchall()
    return [r[0] for r in rows]


def pending_large_ids(db_path: str) -> list[int]:
    """Every large record, shortest first, for when the small ones are done."""
    from app.services import embeddings
    sql = _pending_where("AND length(COALESCE(transcript_text, polished_text, '')) > ? "
                         "ORDER BY length(COALESCE(transcript_text, polished_text, '')), id")
    with get_db_connection(db_path) as conn:
        rows = conn.execute(sql, (embeddings.EMBED_MODEL, embeddings.EMBED_VERSION,
                                  SMALL_CHARS)).fetchall()
    return [r[0] for r in rows]


class EmbedSweeper:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.done = 0
        self.failed = 0
        self._swept = 0
        self._streak = 0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="embed-sweeper")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        from app.services import embeddings
        self._stop.wait(60)  # let startup (models, pollers, catch-ups) settle first
        while not self._stop.is_set():
            if not embeddings.is_available():
                self._stop.wait(IDLE_SECONDS)
                continue
            self._swept = 0
            self._streak = 0
            after = 0
            while not self._stop.is_set():
                ids = pending_ids(self.db_path, after)
                if not ids:
                    break
                for tid in ids:
                    after = tid
                    if not self._embed_one(tid):
                        return
            for tid in pending_large_ids(self.db_path):
                if not self._embed_one(tid):
                    return
            swept = self._swept
            if swept:
                logger.info("[embed-sweep] pass finished: %d embedded, %d failed", swept, self.failed)
            self._stop.wait(IDLE_SECONDS)


    def _embed_one(self, tid: int) -> bool:
        """Embed one record; False means the sweeper was stopped."""
        from app.services import embeddings
        if self._stop.is_set():
            return False
        try:
            res = embeddings.chunk_and_embed_transcription(self.db_path, tid)
            if res.get("status") == "embedded":
                self.done += 1
                self._swept += 1
            self._streak = 0
        except Exception as e:  # noqa: BLE001 — one bad record must not stop the sweep
            self.failed += 1
            self._streak += 1
            logger.warning("[embed-sweep] tx=%s failed: %s", tid, e)
            if self._streak >= 5:
                # Many failures in a row = the device/model is unwell (e.g. out of
                # memory), not the records: pause instead of failing the whole archive.
                logger.warning("[embed-sweep] %d failures in a row — pausing 10 min", self._streak)
                self._streak = 0
                if self._stop.wait(600):
                    return False
        time.sleep(PAUSE_SECONDS)
        if self._swept and self._swept % 500 == 0:
            logger.info("[embed-sweep] %d embedded so far (last tx=%s)", self.done, tid)
        return True


def start(db_path: str) -> EmbedSweeper | None:
    if os.environ.get("EMBED_SWEEP_ENABLED", "1").strip() in ("0", "false", "no"):
        logger.info("[embed-sweep] disabled (EMBED_SWEEP_ENABLED=0)")
        return None
    s = EmbedSweeper(db_path)
    s.start()
    logger.info("[embed-sweep] started")
    return s
