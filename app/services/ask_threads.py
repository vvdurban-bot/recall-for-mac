"""«Ask the archive» as a conversation (owner request, 2026-11-08).

Before this every question was answered alone: «when is my next game?» right after «do you see
chat КЛ25_Група-2?» searched without the chat, and what the owner told the page was forgotten.

Three pieces, all best-effort (a failure here never blocks the answer itself):

* a thread: ``ask_log.thread_id`` (v63) ties follow-ups to the first question; the answer model
  gets the earlier turns as conversation history;
* a standalone search query: one cheap Claude call turns a follow-up into a self-contained query
  («коли наступна гра в чаті КЛ25_Група-2…»), because retrieval sees only one string;
* owner facts: the same call lists durable facts the owner STATES in the new message
  («КЛ — це Кава-ліга»). Each is saved as a ``note`` record of the archive, so later searches
  find it; the page shows it with an undo (soft delete).
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import date
from typing import Optional

from app.db.connection import get_db_connection
from app.services.models import HAIKU_5_5


logger = logging.getLogger(__name__)

#: How many earlier turns of a thread go to the models. Older ones fall out: the newest
#: context is what a follow-up refers to, and the prompt stays small.
HISTORY_TURNS = int(os.environ.get("RAG_THREAD_TURNS", "6"))
#: An earlier answer is cut for the history: the follow-up needs its gist, not all of it.
HISTORY_ANSWER_CHARS = 1500
PREP_MODEL = os.environ.get("RAG_PREP_MODEL", HAIKU_5_5)
NOTE_SOURCE = "note"
MAX_FACTS = 5

_WEEKDAYS = ("понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя")

_PREP_SYSTEM = (
    "Ти допомагаєш пошуку по особистому архіву власника (його Telegram, пошта, зустрічі, "
    "документи). Тобі дають попередню розмову власника з архівом (може бути порожньою) і його "
    "НОВЕ повідомлення. Поверни JSON з двома полями.\n"
    "query — один самодостатній пошуковий запит українською для НОВОГО повідомлення: "
    "розкрий «там», «цей чат», «а коли?» назвами чатів, людей, проєктів, дат із розмови; "
    "додай відомі з розмови синоніми й скорочення (напр. і «КЛ», і «Кава-ліга»). "
    "Без пояснень, до 40 слів.\n"
    "facts — тривкі факти, які власник САМ стверджує в НОВОМУ повідомленні: що означає "
    "скорочення, хто є хто, його ролі, домовленості, події, уподобання, виправлення. "
    "Кожен факт — окреме повне речення, зрозуміле без розмови (з іменами замість «він», "
    "«там», «я»: власника називай на ім'я, якщо воно відоме). Питання, прохання й команди "
    "до тебе — НЕ факти. Якщо фактів немає — []."
)

_PREP_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "facts": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["query", "facts"],
    "additionalProperties": False,
}


def today_line(today: Optional[date] = None) -> str:
    d = today or date.today()
    return f"Сьогодні: {d.isoformat()}, {_WEEKDAYS[d.weekday()]}."


# ---------------------------------------------------------------- threads

def thread_root(db_path: str, thread_id) -> Optional[int]:
    """The thread's first question id when ``thread_id`` names a UI conversation, else None."""
    try:
        tid = int(thread_id)
    except (TypeError, ValueError):
        return None
    with get_db_connection(db_path) as conn:
        row = conn.execute("SELECT id, thread_id FROM ask_log WHERE id = ? AND channel = 'ui'",
                           (tid,)).fetchone()
    if row is None:
        return None
    return int(row["thread_id"] or row["id"])


def history(db_path: str, root: Optional[int], limit: int = HISTORY_TURNS) -> list[dict]:
    """Earlier turns of a thread, oldest first: [{id, question, answer}]."""
    if not root:
        return []
    with get_db_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT id, question, answer FROM ask_log WHERE (id = ? OR thread_id = ?) "
            "AND channel = 'ui' ORDER BY id DESC LIMIT ?", (root, root, limit)).fetchall()
    return [{"id": r["id"], "question": r["question"] or "",
             "answer": (r["answer"] or "")[:HISTORY_ANSWER_CHARS]} for r in reversed(rows)]


def list_threads(db_path: str, limit: int = 30) -> list[dict]:
    """Recent UI conversations: [{id, question, created_at, last_at, turns}]."""
    with get_db_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT COALESCE(thread_id, id) AS root, COUNT(*) AS turns, MAX(created_at) AS last_at "
            "FROM ask_log WHERE channel = 'ui' GROUP BY root ORDER BY MAX(id) DESC LIMIT ?",
            (limit,)).fetchall()
        out = []
        for r in rows:
            first = conn.execute("SELECT question, created_at FROM ask_log WHERE id = ?",
                                 (r["root"],)).fetchone()
            if first is None:
                continue
            out.append({"id": r["root"], "question": first["question"],
                        "created_at": first["created_at"], "last_at": r["last_at"],
                        "turns": r["turns"]})
    return out


def thread_turns(db_path: str, root: int) -> list[dict]:
    """Every turn of a thread with its sources' names, for reopening it on the page."""
    with get_db_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT id, created_at, question, answer, source_ids_json, rating FROM ask_log "
            "WHERE (id = ? OR thread_id = ?) AND channel = 'ui' ORDER BY id", (root, root)).fetchall()
        out = []
        for r in rows:
            try:
                ids = [int(x) for x in json.loads(r["source_ids_json"] or "[]")]
            except (ValueError, TypeError):
                ids = []
            sources = []
            for tid in ids:
                t = conn.execute(
                    "SELECT id, COALESCE(tg_chat_title, source_name) AS name FROM transcriptions "
                    "WHERE id = ? AND deleted_at IS NULL", (tid,)).fetchone()
                if t is not None:
                    sources.append({"transcription_id": t["id"], "source_name": t["name"]})
            out.append({"id": r["id"], "created_at": r["created_at"], "question": r["question"],
                        "answer": r["answer"] or "", "rating": r["rating"], "sources": sources})
    return out


# ---------------------------------------------------------------- query + facts

def _fallback_query(question: str, hist: list[dict]) -> str:
    prev = " ".join(h["question"] for h in hist[-2:])
    return f"{prev} {question}".strip()


def _parse_prep(text: str) -> Optional[dict]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def owner_name(db_path: str) -> Optional[str]:
    """The archive owner's canonical name (the same source as the Tasks page), or None."""
    try:
        from app.services import task_proposals
        names = task_proposals.owner_names(db_path)
        return names[0] if names else None
    except Exception:
        return None


def prepare(question: str, hist: list[dict], *, client=None, today: Optional[date] = None,
            owner: Optional[str] = None) -> dict:
    """-> {"query": str, "facts": [str]}. Never raises: on any failure the query is the plain
    question (plus the last questions of the thread) and there are no facts."""
    fallback = {"query": _fallback_query(question, hist) if hist else question, "facts": []}
    try:
        if client is None:
            from app.services import text_polishing
            client = text_polishing._get_client()
        convo = "\n\n".join(
            f"Власник: {h['question']}\nАрхів: {h['answer'][:600]}" for h in hist) or "(порожня)"
        resp = client.messages.create(
            model=PREP_MODEL, max_tokens=2000,
            system=_PREP_SYSTEM,
            output_config={"effort": "low",
                           "format": {"type": "json_schema", "schema": _PREP_SCHEMA}},
            messages=[{"role": "user", "content":
                       f"{today_line(today)}"
                       + (f" Власник архіву: {owner}." if owner else "")
                       + f"\n\nРОЗМОВА:\n{convo}\n\nНОВЕ ПОВІДОМЛЕННЯ:\n{question}"}],
        )
        text = "".join(getattr(b, "text", "") for b in resp.content if b.type == "text")
        data = _parse_prep(text)
        if not data:
            logger.warning("[ask] prepare: no JSON in the answer")
            return fallback
        query = str(data.get("query") or "").strip() or fallback["query"]
        facts = [str(f).strip() for f in (data.get("facts") or []) if str(f).strip()]
        return {"query": query, "facts": facts[:MAX_FACTS]}
    except Exception as e:  # network, key, model — the answer goes on without this layer
        logger.warning("[ask] prepare failed: %s", e)
        return fallback


# ---------------------------------------------------------------- notes

def save_notes(db_path: str, facts: list[str], *, today: Optional[date] = None) -> list[dict]:
    """Each fact → a ``note`` record of the archive (found by later searches). An identical
    live note is not duplicated. -> [{id, text}]."""
    day = (today or date.today()).isoformat()
    out = []
    with get_db_connection(db_path) as conn:
        for fact in facts:
            fact = fact.strip()[:1000]
            if not fact:
                continue
            same = conn.execute(
                "SELECT id FROM transcriptions WHERE source_type = ? AND transcript_text = ? "
                "AND deleted_at IS NULL", (NOTE_SOURCE, fact)).fetchone()
            if same is not None:
                out.append({"id": same["id"], "text": fact, "existing": True})
                continue
            tid = conn.execute(
                "INSERT INTO transcriptions (source_type, source_name, transcript_text, language, "
                "meeting_date, mail_enrich) VALUES (?, ?, ?, 'uk', ?, 0)",
                (NOTE_SOURCE, "Нотатка: " + fact[:80], fact, day)).lastrowid
            out.append({"id": tid, "text": fact})
        conn.commit()
    return out


def forget_note(db_path: str, note_id: int) -> bool:
    """Undo a remembered fact: soft delete (the same «deleted_at» as the library's delete)."""
    with get_db_connection(db_path) as conn:
        cur = conn.execute(
            "UPDATE transcriptions SET deleted_at = ? WHERE id = ? AND source_type = ? "
            "AND deleted_at IS NULL", (time.time(), int(note_id), NOTE_SOURCE))
        conn.commit()
    return cur.rowcount > 0
