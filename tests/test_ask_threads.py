"""«Ask the archive» as a conversation (owner 2026-11-08): threads, a standalone search query for a
follow-up, facts the owner states saved as notes. Offline: Claude and retrieval are fakes."""
from __future__ import annotations

import json
import sqlite3
from datetime import date

import pytest
from flask import Flask

from app.blueprints.memory import memory_bp
from app.core import auth
from app.db.migrations import init_database
from app.services import ask_threads, enrichment, rag
from app.services import models as models_mod

UI = {auth.UI_TOKEN_HEADER: auth.ui_token()}


class _Usage:
    input_tokens, output_tokens, cache_read_input_tokens = 100, 20, 0


class _Block:
    def __init__(self, text):
        self.type, self.text = "text", text


class _Final:
    def __init__(self, text):
        self.content = [_Block(text)]
        self.model = models_mod.HAIKU_5_5
        self.usage = _Usage()


class _Stream:
    def __init__(self, text):
        self._text = text

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    @property
    def text_stream(self):
        return iter([self._text])

    def get_final_message(self):
        return _Final(self._text)


class FakeClient:
    """`messages.create` answers the prepare call, `messages.stream` the answer."""

    def __init__(self, prep=None, answer="Відповідь [1]"):
        self.prep = prep
        self.answer = answer
        self.stream_calls: list[dict] = []
        self.create_calls: list[dict] = []

    def with_options(self, **kw):
        return self

    @property
    def messages(self):
        return self

    def create(self, **kw):
        self.create_calls.append(kw)
        if isinstance(self.prep, Exception):
            raise self.prep
        return _Final(json.dumps(self.prep or {"query": "", "facts": []}, ensure_ascii=False))

    def stream(self, **kw):
        self.stream_calls.append(kw)
        return _Stream(self.answer)


CHUNKS = [{"transcription_id": 7, "source_name": "КЛ25_Група-2", "source_type": "telegram",
           "text": "на вівторок на 20", "meeting_date": "2026-11-04", "speaker": "Мих"}]


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "ask.db")
    init_database(path)
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO transcriptions (id, source_type, source_name, transcript_text) "
                 "VALUES (7, 'telegram', 'КЛ25_Група-2', 'на вівторок на 20')")
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient()
    searched: list[str] = []

    def search(db_path, q, **kw):
        searched.append(q)
        return {"chunks": list(CHUNKS), "vector_available": True}

    monkeypatch.setattr(rag.retrieval, "search", search)
    monkeypatch.setattr(rag.retrieval, "attach_thread_context", lambda db_path, chunks: chunks)
    monkeypatch.setattr(rag.retrieval, "attach_comments", lambda db_path, chunks: [])
    monkeypatch.setattr(rag.text_polishing, "_get_client", lambda: client)
    client.searched = searched
    return client


def _frames(gen):
    out = []
    for f in gen:
        head, _, data = f.partition("\ndata: ")
        out.append((head.replace("event: ", ""), json.loads(data.strip())))
    return out


def _rows(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM ask_log ORDER BY id")]
    finally:
        conn.close()


# ---------------------------------------------------------------- prepare

def test_prepare_parses_query_and_caps_facts():
    client = FakeClient(prep={"query": "наступна гра КЛ25_Група-2 Кава-ліга",
                              "facts": [f"факт {i}" for i in range(9)] + ["  "]})
    res = ask_threads.prepare("а коли гра?", [{"question": "бачиш КЛ25_Група-2?", "answer": "так"}],
                              client=client, today=date(2026, 11, 8))
    assert res["query"] == "наступна гра КЛ25_Група-2 Кава-ліга"
    assert res["facts"] == [f"факт {i}" for i in range(ask_threads.MAX_FACTS)]
    sent = client.create_calls[0]["messages"][0]["content"]
    assert "Сьогодні: 2026-11-08, неділя." in sent and "бачиш КЛ25_Група-2?" in sent


def test_prepare_failure_falls_back_to_the_thread_questions():
    hist = [{"question": "бачиш чат КЛ25_Група-2?", "answer": "так"}]
    res = ask_threads.prepare("коли гра?", hist, client=FakeClient(prep=RuntimeError("down")))
    assert res == {"query": "бачиш чат КЛ25_Група-2? коли гра?", "facts": []}
    assert ask_threads.prepare("коли гра?", [], client=FakeClient(prep=RuntimeError("x"))) == \
        {"query": "коли гра?", "facts": []}


# ---------------------------------------------------------------- notes

def test_notes_are_saved_once_and_forgotten_softly(db):
    first = ask_threads.save_notes(db, ["КЛ — це Кава-ліга."], today=date(2026, 11, 8))
    again = ask_threads.save_notes(db, ["КЛ — це Кава-ліга."])
    assert again[0]["id"] == first[0]["id"] and again[0].get("existing")
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT source_type, transcript_text, meeting_date, deleted_at "
                       "FROM transcriptions WHERE id = ?", (first[0]["id"],)).fetchone()
    assert row == ("note", "КЛ — це Кава-ліга.", "2026-11-08", None)
    assert ask_threads.forget_note(db, first[0]["id"]) is True
    assert ask_threads.forget_note(db, first[0]["id"]) is False      # already forgotten
    assert ask_threads.forget_note(db, 7) is False                   # not a note: untouched
    assert conn.execute("SELECT deleted_at FROM transcriptions WHERE id = 7").fetchone()[0] is None
    conn.close()


# ---------------------------------------------------------------- the conversation

def test_follow_up_keeps_the_thread_and_searches_with_its_context(db, fake):
    fake.prep = {"query": "бачиш чат КЛ25_Група-2", "facts": []}
    first = _frames(rag.answer_question_stream(db, "Бачиш чат КЛ25_Група-2?"))
    done1 = dict(first)["done"]
    root = done1["thread_id"]
    assert root == done1["ask_id"]

    fake.prep = {"query": "наступна гра КЛ25_Група-2 вівторок", "facts": []}
    second = _frames(rag.answer_question_stream(db, "А коли наступна гра?", thread_id=root))
    done2 = dict(second)["done"]
    assert done2["thread_id"] == root

    assert fake.searched == ["бачиш чат КЛ25_Група-2", "наступна гра КЛ25_Група-2 вівторок"]
    msgs = fake.stream_calls[1]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert msgs[0]["content"] == "ПИТАННЯ: Бачиш чат КЛ25_Група-2?"
    assert msgs[1]["content"] == "Відповідь [1]"
    assert msgs[2]["content"].startswith("Сьогодні: ")
    rows = _rows(db)
    assert [r["thread_id"] for r in rows] == [None, root]


def test_stated_facts_are_remembered_and_shown(db, fake):
    fake.prep = {"query": "Кава-ліга КЛ", "facts": ["КЛ — це Кава-ліга."]}
    frames = _frames(rag.answer_question_stream(db, "КЛ — це Кава-ліга, запамʼятай"))
    events = [e for e, _ in frames]
    assert events.index("remembered") < events.index("delta")
    notes = dict(frames)["remembered"]["notes"]
    assert [n["text"] for n in notes] == ["КЛ — це Кава-ліга."]
    assert "ЗАПАМ'ЯТОВАНО З ЦЬОГО ПОВІДОМЛЕННЯ" in fake.stream_calls[0]["messages"][-1]["content"]


def test_mcp_questions_stay_one_shot(db, fake):
    fake.prep = {"query": "ІНШЕ", "facts": ["не має зберегтися"]}
    first = dict(_frames(rag.answer_question_stream(db, "питання", channel="mcp")))["done"]
    frames = _frames(rag.answer_question_stream(db, "ще", channel="mcp",
                                                thread_id=first["ask_id"]))
    assert fake.create_calls == []                  # no prepare call, no notes
    assert fake.searched == ["питання", "ще"]
    assert dict(frames)["done"]["thread_id"] == dict(frames)["done"]["ask_id"]
    assert len(fake.stream_calls[1]["messages"]) == 1


def test_unknown_thread_starts_a_new_one(db, fake):
    done = dict(_frames(rag.answer_question_stream(db, "питання", thread_id=999)))["done"]
    assert done["thread_id"] == done["ask_id"]
    assert _rows(db)[0]["thread_id"] is None


# ---------------------------------------------------------------- routes

@pytest.fixture
def client(db, monkeypatch):
    app = Flask(__name__)
    app.config["DATABASE"] = db
    app.register_blueprint(memory_bp)
    monkeypatch.setattr(enrichment, "is_available", lambda: True)
    return app.test_client()


def test_threads_routes_are_owner_only(client):
    assert client.get("/api/memory/ask/threads").status_code == 403
    assert client.get("/api/memory/ask/threads/1").status_code == 403
    assert client.post("/api/memory/ask/notes/1/forget").status_code == 403


def test_threads_list_and_reopen(client, db, fake):
    root = dict(_frames(rag.answer_question_stream(db, "Перше")))["done"]["thread_id"]
    _frames(rag.answer_question_stream(db, "Друге", thread_id=root))
    _frames(rag.answer_question_stream(db, "Окрема розмова"))
    threads = client.get("/api/memory/ask/threads", headers=UI).get_json()["threads"]
    assert [(t["question"], t["turns"]) for t in threads] == [("Окрема розмова", 1), ("Перше", 2)]
    d = client.get(f"/api/memory/ask/threads/{root}", headers=UI).get_json()
    assert [t["question"] for t in d["turns"]] == ["Перше", "Друге"]
    assert d["turns"][0]["sources"] == [{"transcription_id": 7, "source_name": "КЛ25_Група-2"}]
    assert client.get("/api/memory/ask/threads/999", headers=UI).status_code == 404


def test_stream_route_passes_the_thread_only_from_the_owner_screen(client, db, fake):
    root = dict(_frames(rag.answer_question_stream(db, "Перше")))["done"]["thread_id"]
    client.post("/api/memory/ask/stream", json={"question": "Друге", "thread_id": root},
                headers=UI).get_data()
    client.post("/api/memory/ask/stream", json={"question": "Агент", "thread_id": root}).get_data()
    rows = _rows(db)
    assert [(r["question"], r["thread_id"]) for r in rows] == [
        ("Перше", None), ("Друге", root), ("Агент", None)]
    assert client.post("/api/memory/ask/stream", json={"question": "x", "thread_id": "abc"},
                       headers=UI).status_code == 400


def test_forget_note_route(client, db):
    note = ask_threads.save_notes(db, ["Факт власника."])[0]
    assert client.post(f"/api/memory/ask/notes/{note['id']}/forget", headers=UI).status_code == 200
    assert client.post(f"/api/memory/ask/notes/{note['id']}/forget", headers=UI).status_code == 404
