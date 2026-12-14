"""Create a task by voice: nothing is saved before the owner confirms the draft."""
import struct

import pytest
from flask import Flask

from app.blueprints.memory import memory_bp
from app.core import auth
from app.db.connection import get_db_connection
from app.db.migrations import init_database
from app.services import commitments, local_llm, task_proposals, voice_task

UI = {auth.UI_TOKEN_HEADER: auth.ui_token()}
LOUD = struct.pack("<h", 3000) * 16000
QUIET = struct.pack("<h", 3) * 16000


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "voice.db")
    init_database(path)
    with get_db_connection(path) as conn:
        conn.execute("INSERT INTO categories (id, name, slug) VALUES (77, 'CFO(Group)', 'cfo')")
        conn.execute("INSERT INTO entities (id, type, canonical_name, normalized_name) "
                     "VALUES (5, 'person', 'Тест Власник', 'тест власник')")
        conn.commit()
    return path


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(task_proposals, "owner_names", lambda _db: ["Тест Власник"])
    app = Flask(__name__)
    app.config.update(TESTING=True, DATABASE=db)
    app.register_blueprint(memory_bp)
    return app.test_client()


class _Frame:
    def __init__(self, data):
        self.data = data


class _FakeMic:
    def __init__(self, pcm):
        self.pcm, self.closed = pcm, False

    def start(self):
        pass

    def drain(self, timeout=0.0):
        pcm, self.pcm = self.pcm, b""
        return [_Frame(pcm)] if pcm else []

    def close(self):
        self.closed = True


def _llm(monkeypatch, data):
    monkeypatch.setattr(local_llm, "generate_json", lambda *a, **k: {"data": data, "raw": {}})


def _count(db, table):
    with get_db_connection(db) as conn:
        return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


def test_draft_fills_the_fields_and_saves_nothing(db, monkeypatch):
    _llm(monkeypatch, {"task": "підготувати звіт", "direction": "CFO(Group)", "due": "завтра"})
    before = _count(db, "action_items")
    from datetime import date
    d = voice_task.draft(db, "сказане", today=date(2026, 11, 7))
    assert d == {"task": "Підготувати звіт", "category_id": 77, "due": "завтра",
                 "due_date": "2026-11-08", "llm_failed": False}
    assert _count(db, "action_items") == before


def test_a_model_failure_keeps_the_words_as_the_task(db, monkeypatch):
    def boom(*a, **k):
        raise local_llm.LocalLLMError("no ollama")
    monkeypatch.setattr(local_llm, "generate_json", boom)
    d = voice_task.draft(db, "Зателефонувати в банк")
    assert d["task"] == "Зателефонувати в банк" and d["llm_failed"] is True
    assert d["category_id"] is None and d["due_date"] is None


def test_an_unknown_direction_from_the_model_is_dropped(db, monkeypatch):
    _llm(monkeypatch, {"task": "Задача", "direction": "Вигадана", "due": None})
    assert voice_task.draft(db, "сказане")["category_id"] is None


def test_silence_is_reported_and_the_microphone_is_released(db):
    mic = _FakeMic(QUIET)
    voice_task._capture.start(lambda: (mic, 16000, 1))
    with pytest.raises(voice_task.VoiceError) as e:
        voice_task.finish(db)
    assert e.value.code == "silence" and mic.closed


def test_stop_without_start_is_refused(db):
    voice_task.cancel()
    with pytest.raises(voice_task.VoiceError) as e:
        voice_task.finish(db)
    assert e.value.code == "not_started"


def test_cancel_releases_the_microphone_and_drops_the_audio(db):
    mic = _FakeMic(LOUD)
    voice_task._capture.start(lambda: (mic, 16000, 1))
    voice_task.cancel()
    assert mic.closed and voice_task._capture._chunks == []


def test_a_new_start_releases_an_abandoned_microphone():
    first, second = _FakeMic(LOUD), _FakeMic(LOUD)
    voice_task._capture.start(lambda: (first, 16000, 1))
    voice_task._capture.start(lambda: (second, 16000, 1))
    assert first.closed and not second.closed
    voice_task.cancel()


def test_finish_recognizes_and_removes_the_audio_file(db, monkeypatch):
    import os
    seen = {}

    class Manager:
        def transcribe_with_progress(self, path, **kw):
            seen["path"], seen["kw"] = path, kw
            return {"text": " Написати Адаму. "}

    from app import state
    monkeypatch.setattr(state, "whisper_manager", Manager(), raising=False)
    _llm(monkeypatch, {"task": "Написати Адаму", "direction": None, "due": None})
    voice_task._capture.start(lambda: (_FakeMic(LOUD), 16000, 1))
    res = voice_task.finish(db)
    assert res["heard"] == "Написати Адаму." and res["draft"]["task"] == "Написати Адаму"
    assert "CFO(Group)" in seen["kw"]["decode_options"]["initial_prompt"]
    assert not os.path.exists(seen["path"])


def test_create_makes_an_open_task_of_the_owner_with_the_words_as_source(client, db):
    r = client.post("/api/memory/action-items", headers=UI, json={
        "task": "Підготувати звіт", "category_id": 77, "due_date": "2026-11-20",
        "transcript": "Напрямок CFO, підготувати звіт"})
    assert r.status_code == 200
    item = r.get_json()["item_id"]
    data = client.get("/api/memory/action-items?owner=me").get_json()
    row = next(a for a in data["action_items"] if a["id"] == item)
    assert row["status"] == "open" and row["category_id"] == 77 and row["due_date"] == "2026-11-20"
    assert row["owner_canonical"] == "Тест Власник" and row["source_type"] == "voice_task"
    with get_db_connection(db) as conn:
        t = conn.execute("SELECT transcript_text, mail_enrich, category_id FROM transcriptions "
                         "WHERE id = ?", (row["transcription_id"],)).fetchone()
        ev = conn.execute("SELECT action, source FROM action_item_events WHERE item_id = ?",
                          (item,)).fetchone()
    assert t["transcript_text"] == "Напрямок CFO, підготувати звіт"
    assert t["mail_enrich"] == 0 and t["category_id"] == 77, "the indexer must not re-extract it"
    assert (ev["action"], ev["source"]) == ("create", "web")


def test_a_task_without_a_direction_waits_unsorted(client):
    item = client.post("/api/memory/action-items", headers=UI,
                       json={"task": "Без напрямку"}).get_json()["item_id"]
    rows = client.get("/api/memory/action-items?category_id=none").get_json()["action_items"]
    assert [a["id"] for a in rows] == [item]


@pytest.mark.parametrize("body", [
    {"task": "   "},
    {"task": "Задача", "due_date": "не дата"},
    {"task": "Задача", "category_id": 99999},
    {"task": "Задача", "category_id": "77"},
    {"task": 5},
])
def test_a_bad_task_is_refused_and_nothing_is_written(client, db, body):
    assert client.post("/api/memory/action-items", headers=UI, json=body).status_code == 400
    assert _count(db, "action_items") == 0 and _count(db, "transcriptions") == 0


@pytest.mark.parametrize("path", ["/voice/start", "/voice/stop", "/voice/cancel", ""])
def test_agents_cannot_use_the_microphone_or_create_tasks(client, path):
    r = client.post("/api/memory/action-items" + path, json={"task": "Задача"})
    assert r.status_code == 403


def test_a_created_task_stays_visible_when_a_digest_retells_it(db):
    item = commitments.create_task(db, "Розібратися з банками", owner_name="Тест Власник",
                                   source="web")["item_id"]
    with get_db_connection(db) as conn:
        conn.execute("INSERT INTO transcriptions (id, source_type, source_name, meeting_date) "
                     "VALUES (900, 'email', 'Звіт', '2030-01-01')")
        retold = conn.execute(
            "INSERT INTO action_items (transcription_id, task, owner_name, owner_entity_id, status) "
            "VALUES (900, 'Розібратися з банками', 'Тест Власник', 5, 'open')").lastrowid
        conn.commit()
    commitments.dedup(db)
    with get_db_connection(db) as conn:
        assert conn.execute("SELECT dup_of FROM action_items WHERE id = ?",
                            (retold,)).fetchone()["dup_of"] == item
        assert conn.execute("SELECT dup_of FROM action_items WHERE id = ?",
                            (item,)).fetchone()["dup_of"] is None
