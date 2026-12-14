"""How much disk Recall takes and how much is left (owner 2026-11-09).

The archive keeps growing (Telegram, mail, documents, embeddings), so the owner wants to see,
refreshed every 30 minutes: what Recall takes, by part, and what is still free on the disk —
in the sidebar of the app, in Settings, and once per MCP session.

:func:`measure` walks the folders (≈5–10 s, so it runs on a background thread, never in a
request) and :func:`save` keeps one row per pass in ``storage_snapshots`` (v66), so growth over
a day / a week can be shown. Free space is read live (cheap) whenever it is shown.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parents[2]
SCAN_EVERY_SEC = 30 * 60
VECTOR_BYTES = 1024 * 4
KEEP_DAYS = 90
# Low-space thresholds for the warning colour (whichever is hit first).
WARN_FREE_BYTES = 30 * 1024 ** 3
WARN_FREE_SHARE = 0.10
CRIT_FREE_BYTES = 10 * 1024 ** 3

# (key, folders) — measured separately; everything else under the repo is «app».
_REPO_PARTS = (
    ("telegram_media", ("telegram_media",)),
    ("db_backups", ("db_backups",)),
    ("recordings", ("recordings",)),
    ("files", ("documents", "uploads", "youtube_downloads", "transcripts")),
)
_HOME_PARTS = (
    ("models", (Path.home() / ".cache" / "huggingface", Path.home() / ".ollama" / "models")),
)


def _size(path: Path) -> int:
    """Bytes a file or folder really takes on disk (allocated blocks, symlinks not followed)."""
    try:
        st = path.lstat()
    except OSError:
        return 0
    if not path.is_dir() or path.is_symlink():
        return getattr(st, "st_blocks", 0) * 512 or st.st_size
    total = 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        else:
                            s = e.stat(follow_symlinks=False)
                            total += getattr(s, "st_blocks", 0) * 512 or s.st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def disk(path: Path | str = REPO) -> dict:
    """{total, free, used} of the volume that holds ``path`` — read live."""
    u = shutil.disk_usage(str(path))
    return {"total": u.total, "free": u.free, "used": u.used}


def level(free: int, total: int) -> str:
    """'ok' | 'warn' | 'crit' for the free space left."""
    if free < CRIT_FREE_BYTES:
        return "crit"
    if free < WARN_FREE_BYTES or (total and free / total < WARN_FREE_SHARE):
        return "warn"
    return "ok"


def measure(db_path: str, repo: Path = REPO) -> dict:
    """One pass: Recall's parts in bytes + the disk. Never raises on a missing folder."""
    t0 = time.time()
    db = Path(db_path)
    if not db.is_absolute():
        db = repo / db
    parts: dict[str, int] = {}
    parts["database"] = sum(_size(Path(str(db) + sfx)) for sfx in ("", "-wal", "-shm"))
    counted = {db.name, db.name + "-wal", db.name + "-shm"}
    for key, folders in _REPO_PARTS:
        parts[key] = sum(_size(repo / f) for f in folders)
        counted.update(folders)
    app_bytes = 0
    try:
        with os.scandir(repo) as it:
            for e in it:
                if e.name not in counted:
                    app_bytes += _size(Path(e.path))
    except OSError:
        pass
    parts["app"] = app_bytes
    for key, folders in _HOME_PARTS:
        parts[key] = sum(_size(Path(f)) for f in folders)
    vectors = 0
    try:
        from app.db.connection import get_db_connection
        with get_db_connection(str(db)) as conn:
            # rows × one e5 vector (1024 float32 = 4 KB): reading the blobs themselves
            # takes ~40 s on a 5 GB base, a row count takes a fraction of a second.
            for table in ("chunks", "comment_chunks"):
                try:
                    vectors += conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] \
                        * VECTOR_BYTES
                except Exception:  # noqa: BLE001 — a table of an older schema
                    pass
    except Exception as e:  # noqa: BLE001
        logger.debug("[storage] vectors not measured: %s", e)
    d = disk(repo)
    return {"ts": time.time(), "parts": parts, "recall": sum(parts.values()),
            "vectors": vectors, "disk_total": d["total"], "disk_free": d["free"],
            "seconds": round(time.time() - t0, 1)}


def save(db_path: str, snap: dict) -> None:
    from app.db.connection import get_db_connection
    with get_db_connection(db_path) as conn:
        conn.execute("INSERT INTO storage_snapshots (ts, recall_bytes, free_bytes, total_bytes, "
                     "detail_json) VALUES (?,?,?,?,?)",
                     (snap["ts"], snap["recall"], snap["disk_free"], snap["disk_total"],
                      json.dumps({"parts": snap["parts"], "vectors": snap["vectors"]})))
        conn.execute("DELETE FROM storage_snapshots WHERE ts < ?",
                     (time.time() - KEEP_DAYS * 86400,))
        conn.commit()


def latest(db_path: str) -> Optional[dict]:
    """The last pass + growth over a day and a week + the live free space. None before any pass."""
    from app.db.connection import get_db_connection
    with get_db_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM storage_snapshots ORDER BY ts DESC LIMIT 1").fetchone()
        if row is None:
            return None

        def ago(seconds: float) -> Optional[int]:
            r = conn.execute("SELECT recall_bytes FROM storage_snapshots WHERE ts <= ? "
                             "ORDER BY ts DESC LIMIT 1", (row["ts"] - seconds,)).fetchone()
            return row["recall_bytes"] - r["recall_bytes"] if r else None

        growth = {"day": ago(86400), "week": ago(7 * 86400)}
    detail = json.loads(row["detail_json"] or "{}")
    try:
        d = disk()
        free, total = d["free"], d["total"]
    except OSError:
        free, total = row["free_bytes"], row["total_bytes"]
    return {"measured_at": row["ts"], "recall": row["recall_bytes"],
            "parts": detail.get("parts", {}), "vectors": detail.get("vectors", 0),
            "disk_free": free, "disk_total": total, "level": level(free, total),
            "growth": growth}


def run_once(db_path: str) -> Optional[dict]:
    try:
        snap = measure(db_path)
        save(db_path, snap)
        logger.info("[storage] Recall %.1f GB, free %.1f GB of %.0f GB (%.1fs)",
                    snap["recall"] / 1e9, snap["disk_free"] / 1e9, snap["disk_total"] / 1e9,
                    snap["seconds"])
        return snap
    except Exception as e:  # noqa: BLE001 — a lost pass only delays the numbers
        logger.warning("[storage] pass failed: %s", e)
        return None


_started = False


def start_background(db_path: str, first_delay: float = 60.0) -> None:
    """A daemon thread: one pass a minute after start, then every 30 minutes."""
    global _started
    import sys
    if _started or "pytest" in sys.modules:
        return
    _started = True

    def loop():
        time.sleep(first_delay)
        while True:
            run_once(db_path)
            time.sleep(SCAN_EVERY_SEC)

    threading.Thread(target=loop, name="storage-usage", daemon=True).start()


def gb(n: Optional[int]) -> str:
    return "—" if n is None else f"{n / 1e9:.1f} ГБ"


def mcp_notice(db_path: str) -> str:
    """The one-time line of an MCP session (Ukrainian — the owner's language)."""
    try:
        s = latest(db_path)
    except Exception:  # noqa: BLE001
        s = None
    if s is None:
        d = disk()
        return (f"На диску вільно {gb(d['free'])} з {gb(d['total'])}. "
                "Скільки займає Recall — ще не пораховано (перший підрахунок за хвилину після запуску).")
    p = s["parts"]
    grow = s["growth"]["day"]
    warn = {"warn": " Місця лишається мало.", "crit": " Місця майже не лишилося!"}.get(s["level"], "")
    return (f"Recall займає {gb(s['recall'])} (база {gb(p.get('database'))}, з них вектори пошуку "
            f"{gb(s['vectors'])}; Telegram-медіа {gb(p.get('telegram_media'))}; копії бази "
            f"{gb(p.get('db_backups'))}; моделі ШІ {gb(p.get('models'))})"
            + (f", за добу {'+' if grow >= 0 else ''}{gb(grow)}" if grow is not None else "")
            + f". На диску вільно {gb(s['disk_free'])} з {gb(s['disk_total'])}.{warn}")
