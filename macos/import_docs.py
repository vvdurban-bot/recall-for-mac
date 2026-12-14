"""Bulk-import the owner's work documents into Recall WITHOUT copying and WITHOUT Claude (macOS).

- Walks the folders with the same filters as scan_folders.py (no code/tooling trees, no Recall).
- Documents only (pdf/docx/pptx/xlsx/csv/txt/md); scanned PDFs get Tesseract OCR.
- Each file is parsed in place (the record points at the original path — no 18 GB copy) and
  saved as a document. No Claude card and no Claude table descriptions (both paid, per file);
  vectors come from the server's embed sweeper (app/services/embed_sweeper.py), locally.
- Resumable: processed paths go to macos/import_docs.done.tsv; a re-run skips them.
- Updates (2026-11-05): macos/import_docs.seen.tsv keeps each file's mtime/size as last read. A file
  edited since then is re-read; when its text changed, its EXISTING record is updated in place (same
  id, so comments/links stay) and embedded_at is cleared so the embed sweeper re-indexes it. A changed
  file without a live record of its own (was a duplicate/error/no text) is ingested as new.
  First run without the seen file: a file counts as changed if it was modified after its record's
  parsed_at (catches edits made between the first import and the switch-on).

    .venv/bin/python macos/import_docs.py ~/Desktop/Проекти ~/Desktop/GPTCode ...
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
sys.path.insert(0, os.path.join(ROOT, "macos"))

from scan_folders import walk  # noqa: E402

DONE_FILE = os.path.join(ROOT, "macos", "import_docs.done.tsv")
SEEN_FILE = os.path.join(ROOT, "macos", "import_docs.seen.tsv")
log = logging.getLogger("import_docs")


def load_done() -> set[str]:
    try:
        with open(DONE_FILE, encoding="utf-8") as f:
            return {line.split("\t", 1)[0] for line in f if line.strip()}
    except OSError:
        return set()


def _stat(path: str):
    try:
        st = os.stat(path)
        return st.st_mtime, st.st_size
    except OSError:
        return None


def load_seen() -> dict[str, tuple[float, int]]:
    seen: dict[str, tuple[float, int]] = {}
    try:
        with open(SEEN_FILE, encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 3:
                    seen[parts[0]] = (float(parts[1]), int(parts[2]))
    except (OSError, ValueError):
        pass
    return seen


def save_seen(seen: dict[str, tuple[float, int]]) -> None:
    tmp = SEEN_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for path, (mtime, size) in sorted(seen.items()):
            f.write(f"{path}\t{mtime:.3f}\t{size}\n")
    os.replace(tmp, SEEN_FILE)


def baseline_seen(db_path: str, paths: list[str]) -> dict[str, tuple[float, int]]:
    """First run: a file with a live record counts as read at its parsed_at (size unknown = -1);
    any other already-processed file counts as read now."""
    from datetime import datetime
    from app.db.connection import get_db_connection
    with get_db_connection(db_path) as conn:
        parsed = {r[0]: r[1] for r in conn.execute(
            "SELECT file_path, MAX(parsed_at) FROM transcriptions WHERE source_type = 'document' "
            "AND deleted_at IS NULL AND file_path IS NOT NULL GROUP BY file_path")}
    seen: dict[str, tuple[float, int]] = {}
    for p in paths:
        st = _stat(p)
        if st is None:
            continue
        at = parsed.get(p)
        if at:
            try:
                seen[p] = (datetime.fromisoformat(at).timestamp(), -1)
                continue
            except ValueError:
                pass
        seen[p] = st
    return seen


def is_changed(st: tuple[float, int], was: tuple[float, int]) -> bool:
    return st[0] > was[0] + 2 or (was[1] >= 0 and st[1] != was[1])


def _worker_init() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for noisy in ("app.services.document_parser", "pdfminer", "fitz"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    import warnings
    warnings.filterwarnings("ignore")
    try:
        os.nice(10)
    except OSError:
        pass


def _ingest_one(db_path: str, path: str) -> str:
    from app.services import document_ingest
    res = document_ingest.ingest_file(db_path, path, original_name=os.path.basename(path),
                                      enrich=False, describe_tables=False, store=None)
    return res["status"]


def _update_one(db_path: str, path: str) -> str:
    """Re-read an edited file: update its own live record in place, or ingest it as new."""
    import time as _time
    from datetime import datetime
    from app.db.connection import get_db_connection
    from app.services import document_parser
    from app.services.document_ingest import structure_json
    with get_db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT id, content_hash FROM transcriptions WHERE source_type = 'document' "
            "AND file_path = ? AND deleted_at IS NULL ORDER BY id DESC LIMIT 1", (path,)).fetchone()
    if row is None:
        return _ingest_one(db_path, path)
    t0 = _time.time()
    try:
        parsed = document_parser.parse_document(path, filename=os.path.basename(path))
    except Exception:  # noqa: BLE001 — keep the old text if the new version cannot be read
        return "update_error"
    if parsed.get("content_hash") and parsed.get("content_hash") == row[1]:
        return "unchanged"
    with get_db_connection(db_path) as conn:
        conn.execute(
            "UPDATE transcriptions SET transcript_text = ?, structure_json = ?, doc_type = ?, "
            "page_count = ?, byte_size = ?, content_hash = ?, parsed_at = ?, parser_version = ?, "
            "processing_time = ?, embedded_at = NULL WHERE id = ?",
            (parsed["text"], structure_json(parsed), parsed["doc_type"], parsed.get("page_count"),
             parsed.get("byte_size"), parsed.get("content_hash"),
             datetime.now().isoformat(timespec="seconds"), parsed.get("parser_version"),
             round(_time.time() - t0, 3), row[0]))
        conn.commit()
    return "updated"


def _process_one(db_path: str, path: str, update: bool) -> str:
    return _update_one(db_path, path) if update else _ingest_one(db_path, path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folders", nargs="*")
    ap.add_argument("--loose", action="append", default=[],
                    help="folder whose top-level files only are imported (e.g. ~/Desktop)")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=300, help="seconds per file")
    a = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for noisy in ("app.services.document_parser", "pdfminer", "fitz"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        os.nice(10)
    except OSError:
        pass

    from config import Config
    db_path = str(Config.BASE_DIR / Config.DATABASE)

    files: list[str] = []
    for loose in a.loose:
        loose = os.path.expanduser(loose)
        for k, p, _size in walk(loose):
            if k == "docs" and os.path.dirname(p) == loose:
                files.append(p)
    for folder in a.folders:
        for k, p, _size in walk(os.path.expanduser(folder)):
            if k == "docs":
                files.append(p)
    done = load_done()
    seen = load_seen()
    if not seen:
        seen = baseline_seen(db_path, [p for p in files if p in done])
        save_seen(seen)
    new = [p for p in files if p not in done]
    changed = []
    for p in files:
        if p in done:
            st = _stat(p)
            if st is not None and (p not in seen or is_changed(st, seen[p])):
                changed.append(p)
    todo = new + changed
    is_update = set(changed)
    log.info("found %d documents: %d new, %d changed since last read", len(files), len(new),
             len(changed))

    stats: dict[str, int] = {}
    t0 = time.time()
    n = 0
    pending = list(todo)
    with open(DONE_FILE, "a", encoding="utf-8") as out:
        def record(path: str, status: str) -> None:
            nonlocal n
            n += 1
            stats[status] = stats.get(status, 0) + 1
            if path not in is_update:
                out.write(f"{path}\t{status}\n")
                out.flush()
            st = _stat(path)
            if st is not None:
                seen[path] = st
            if n % 100 == 0 or n == len(todo):
                rate = n / max(time.time() - t0, 1)
                log.info("%d/%d  %s  (%.1f files/min, ~%.0f min left)", n, len(todo), stats,
                         rate * 60, (len(todo) - n) / rate / 60)

        # A worker pool with a per-file deadline: a malformed PDF can hang MuPDF forever
        # (seen: 0% CPU inside fz_open_document). On a timeout the pool is killed, the file is
        # recorded as "timeout" and the other in-flight files are retried in a fresh pool.
        while pending:
            pool = ProcessPoolExecutor(max_workers=a.workers, initializer=_worker_init)
            inflight: dict = {}
            broken = False
            try:
                while (pending or inflight) and not broken:
                    while pending and len(inflight) < a.workers * 2:
                        path = pending.pop(0)
                        inflight[pool.submit(_process_one, db_path, path, path in is_update)] = (path, time.time())
                    done_set, _ = wait(list(inflight), timeout=5, return_when=FIRST_COMPLETED)
                    for fut in done_set:
                        path, _t = inflight.pop(fut)
                        try:
                            status = fut.result()
                        except Exception as e:  # noqa: BLE001
                            log.warning("failed %s: %s", path, e)
                            status = "error"
                        record(path, status)
                    now = time.time()
                    # Only files a worker has actually started can time out.
                    running = [f for f in inflight if f.running()]
                    for fut in running:
                        path, started = inflight[fut]
                        if now - started > a.timeout:
                            log.warning("timeout (%ds) %s — skipped", a.timeout, path)
                            inflight.pop(fut)
                            record(path, "timeout")
                            broken = True
                    for fut in inflight:
                        if not fut.running() and not fut.done():
                            path, _t = inflight[fut]
                            inflight[fut] = (path, now)  # queued: restart its clock
            finally:
                if broken:
                    pending[:0] = [p for p, _t in inflight.values()]
                    for proc in list(getattr(pool, "_processes", {}).values()):
                        proc.kill()
                    pool.shutdown(wait=False, cancel_futures=True)
                else:
                    pool.shutdown(wait=True)
                save_seen(seen)
    log.info("finished: %s", stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
