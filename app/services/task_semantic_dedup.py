"""Repeats of one task worded differently (owner 2026-11-08).

`commitments.dedup` joins tasks whose words mostly match (Jaccard over tokens). A mail thread
retells a task in other words or another language — «Watch the video referenced by Tom» and
«Переглянути відео, надіслане Томом» — and those stayed apart.

Meaning alone is not enough: the multilingual embedding scores «зустріч з Євгеном о 11:00» and
«зустріч з Володимиром о 11:00» at 0.97. So two steps:

1. candidates — pairs of one owner whose task embeddings are close (a lower bar inside one
   conversation, where repeats are common; a higher one across conversations);
2. a verdict — Claude Haiku reads the pairs in batches and says which are the same action
   (same person, same object). Every verdict is kept (`task_pair_verdicts`, v64), so a pair
   is paid for once.

Confirmed pairs are joined into groups and marked like `dedup` does: `dup_of` → the kept row
(the owner's decision first, then a task he sorted/moved, then the newest), a direction the
owner gave a repeat moves to the kept row. A row the owner decided on is never marked.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Optional

from app.db.connection import get_db_connection
from app.services.models import HAIKU_5_5

logger = logging.getLogger(__name__)

SAME_CONV_MIN = float(os.environ.get("TASK_SEMDUP_SAME_CONV", "0.88"))
CROSS_CONV_MIN = float(os.environ.get("TASK_SEMDUP_CROSS_CONV", "0.93"))
JUDGE_MODEL = os.environ.get("TASK_SEMDUP_MODEL", HAIKU_5_5)
BATCH = 25
MAX_PAIRS = int(os.environ.get("TASK_SEMDUP_MAX_PAIRS", "1500"))

_JUDGE_SYSTEM = (
    "Ти перевіряєш список задач на повтори. Тобі дають пронумеровані ПАРИ задач однієї "
    "людини. Пара — ТА САМА задача, якщо це одна й та сама дія з тим самим предметом і тими "
    "самими людьми, навіть якщо сказано іншими словами, іншою мовою, коротше чи детальніше "
    "(«Watch the video referenced by Tom» = «Переглянути відео, надіслане Томом»). "
    "РІЗНІ задачі: інша людина («зустріч з Євгеном» ≠ «зустріч з Володимиром»), інший "
    "проєкт чи обʼєкт («бюджет Наукового парку» ≠ «бюджет УВЛ»), інша сума, інший документ, "
    "інший крок того самого процесу («надіслати фото NDA» ≠ «надіслати оригінал NDA поштою»). "
    "Якщо сумніваєшся — різні. Поверни JSON: same — номери пар, що є ТІЄЮ САМОЮ задачею."
)
_JUDGE_SCHEMA = {
    "type": "object",
    "properties": {"same": {"type": "array", "items": {"type": "integer"}}},
    "required": ["same"],
    "additionalProperties": False,
}


def _rows(db_path: str) -> list[dict]:
    with get_db_connection(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT ai.id, ai.task, ai.owner_entity_id, ai.owner_name, ai.category_id, "
            "COALESCE(t.meeting_date, substr(t.created_at,1,10)) AS anchor, "
            "CASE WHEN t.source_type = 'email' THEN 'm' || t.mail_account_id || ':' || "
            "     COALESCE(t.mail_thread_key, t.id) "
            "     WHEN t.tg_thread_id IS NOT NULL THEN 'g' || t.tg_thread_id "
            "     ELSE 't' || COALESCE(t.id, ai.id) END AS conv, "
            "(ai.category_id IS NOT NULL OR EXISTS (SELECT 1 FROM action_item_events h "
            " WHERE h.item_id = ai.id AND (h.action = 'edit' OR h.action LIKE 'postpone:%') "
            " AND COALESCE(h.old_due_date, '') != COALESCE(h.new_due_date, ''))) AS touched, "
            "CASE WHEN EXISTS (SELECT 1 FROM action_item_events e WHERE e.item_id = ai.id "
            " AND e.action = 'approve' AND e.actor = 'auto') THEN NULL "
            " ELSE ai.decided_at END AS decided_at "
            "FROM action_items ai LEFT JOIN transcriptions t ON t.id = ai.transcription_id "
            "WHERE ai.status IN ('open', 'proposed') AND ai.dup_of IS NULL "
            "AND t.deleted_at IS NULL AND trim(COALESCE(ai.task, '')) <> '' ORDER BY ai.id")]


def _owner_key(r: dict) -> str:
    from app.services.commitments import _normalize_name
    return (str(r["owner_entity_id"]) if r["owner_entity_id"]
            else _normalize_name(r["owner_name"] or ""))


def candidates(rows: list[dict], embed=None) -> list[tuple[int, int, float]]:
    """(a_id, b_id, cosine) for pairs of one owner above the bars, closest first."""
    import numpy as np
    if len(rows) < 2:
        return []
    if embed is None:
        from app.services import embeddings
        embed = embeddings.embed_texts
    vec = np.asarray(embed(["query: " + r["task"] for r in rows]), dtype="float32")
    vec /= np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-9)
    by_owner: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        by_owner.setdefault(_owner_key(r), []).append(i)
    out = []
    for idx in by_owner.values():
        if len(idx) < 2:
            continue
        sims = vec[idx] @ vec[idx].T
        for x in range(len(idx)):
            for y in range(x + 1, len(idx)):
                a, b = rows[idx[x]], rows[idx[y]]
                s = float(sims[x, y])
                bar = SAME_CONV_MIN if a["conv"] == b["conv"] else CROSS_CONV_MIN
                if s >= bar:
                    out.append((min(a["id"], b["id"]), max(a["id"], b["id"]), s))
    out.sort(key=lambda p: -p[2])
    return out


def _known(db_path: str) -> dict[tuple[int, int], int]:
    with get_db_connection(db_path) as conn:
        return {(r["a_id"], r["b_id"]): r["same"]
                for r in conn.execute("SELECT a_id, b_id, same FROM task_pair_verdicts")}


def judge(pairs: list[tuple[str, str]], client=None) -> list[bool]:
    """One verdict per pair (True = the same task). A failed batch counts as «different»."""
    if client is None:
        from app.services import text_polishing
        client = text_polishing._get_client()
    verdicts: list[bool] = []
    for start in range(0, len(pairs), BATCH):
        chunk = pairs[start:start + BATCH]
        listing = "\n".join(f"{i}. А: {a}\n   Б: {b}" for i, (a, b) in enumerate(chunk, 1))
        same: set[int] = set()
        try:
            resp = client.messages.create(
                model=JUDGE_MODEL, max_tokens=4000, system=_JUDGE_SYSTEM,
                output_config={"effort": "low",
                               "format": {"type": "json_schema", "schema": _JUDGE_SCHEMA}},
                messages=[{"role": "user", "content": listing}])
            text = "".join(getattr(b, "text", "") for b in resp.content if b.type == "text")
            m = re.search(r"\{.*\}", text, re.S)
            data = json.loads(m.group(0)) if m else {}
            same = {int(x) for x in data.get("same", []) if str(x).lstrip("-").isdigit()}
        except Exception as e:  # noqa: BLE001 — a lost batch only delays these pairs
            logger.warning("[semdup] judge batch failed: %s", e)
            verdicts.extend([None] * len(chunk))
            continue
        verdicts.extend((i in same) for i in range(1, len(chunk) + 1))
    return verdicts


def run(db_path: str, *, dry_run: bool = False, embed=None, client=None) -> dict:
    rows = _rows(db_path)
    by_id = {r["id"]: r for r in rows}
    cands = candidates(rows, embed=embed)
    known = _known(db_path)
    todo = [(a, b) for a, b, _ in cands if (a, b) not in known][:MAX_PAIRS]
    stats = {"tasks": len(rows), "candidates": len(cands), "judged": 0, "same": 0,
             "groups": 0, "marked": 0, "samples": [], "dry_run": dry_run}
    if todo:
        verdicts = judge([(by_id[a]["task"], by_id[b]["task"]) for a, b in todo], client=client)
        fresh = [(a, b, int(v)) for (a, b), v in zip(todo, verdicts) if v is not None]
        stats["judged"] = len(fresh)
        if fresh:
            with get_db_connection(db_path) as conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO task_pair_verdicts (a_id, b_id, same, model) "
                    "VALUES (?, ?, ?, ?)", [(a, b, s, JUDGE_MODEL) for a, b, s in fresh])
                conn.commit()
            known.update({(a, b): s for a, b, s in fresh})

    # Groups where EVERY pair is confirmed: a chain («Луці на 5 хв» ~ «на 5 хвилин» ~
    # «Адаму на 5 хвилин») must not join two people. Closest confirmed pairs seed first.
    def same(a: int, b: int) -> bool:
        return known.get((min(a, b), max(a, b))) == 1

    member: dict[int, list[int]] = {}
    for a, b, _ in cands:
        if not same(a, b) or a not in by_id or b not in by_id:
            continue
        stats["same"] += 1
        ga, gb = member.get(a), member.get(b)
        if ga is None and gb is None:
            g = [a, b]
            member[a] = member[b] = g
        elif ga is not None and gb is None:
            if all(same(b, x) for x in ga):
                ga.append(b)
                member[b] = ga
        elif gb is not None and ga is None:
            if all(same(a, x) for x in gb):
                gb.append(a)
                member[a] = gb
    groups: dict[int, list[dict]] = {}
    for g in {id(g): g for g in member.values()}.values():
        groups[g[0]] = [by_id[x] for x in g]

    updates, directions = [], []
    for group in groups.values():
        if len(group) < 2:
            continue
        stats["groups"] += 1
        keep = max(group, key=lambda r: (r["decided_at"] is not None, bool(r["touched"]),
                                         r["anchor"] or "", r["id"]))
        sorted_rows = [r for r in group if r["category_id"] is not None]
        if sorted_rows and keep["category_id"] is None:
            newest = max(sorted_rows, key=lambda r: (r["anchor"] or "", r["id"]))
            directions.append((newest["category_id"], keep["id"]))
        dups = [r for r in group if r["id"] != keep["id"] and r["decided_at"] is None]
        updates += [(keep["id"], r["id"]) for r in dups]
        if len(stats["samples"]) < 20 and dups:
            stats["samples"].append({"keep": keep["task"][:90],
                                     "dups": [r["task"][:90] for r in dups]})
    if updates and not dry_run:
        with get_db_connection(db_path) as conn:
            conn.executemany("UPDATE action_items SET dup_of = ? WHERE id = ? AND dup_of IS NULL",
                             updates)
            conn.executemany("UPDATE action_items SET category_id = ? WHERE id = ?", directions)
            conn.commit()
    stats["marked"] = len(updates)
    logger.info("semdup: tasks=%(tasks)s candidates=%(candidates)s judged=%(judged)s "
                "groups=%(groups)s marked=%(marked)s", stats)
    return stats


def main(argv: Optional[list] = None) -> int:
    import argparse
    try:
        from dotenv import load_dotenv
        from pathlib import Path
        load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    except ImportError:
        pass
    p = argparse.ArgumentParser(prog="task_semantic_dedup")
    p.add_argument("--db", default=os.environ.get("DATABASE", "whisper_history.db"))
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    print(json.dumps(run(args.db, dry_run=args.dry_run), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    raise SystemExit(main())
