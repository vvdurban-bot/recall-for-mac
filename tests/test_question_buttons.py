"""Unanswered questions get ✅ / 🔕 buttons in the Telegram brief; a mark removes the question."""
from __future__ import annotations

import json
import re
from datetime import date

import pytest

from app.db.connection import get_db_connection
from app.db.migrations import init_database
from app.services import brief_actions as ba
from app.services import pipes_cards
from app.services import tg_questions as tq
from tests.test_brief_actions import CHAT, TOKEN, Fake  # noqa: F401 — shared fake transport
from tests.test_tg_questions import ME, NOW, _msg


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_BOT_CHAT_ID", CHAT)
    monkeypatch.setenv("TELEGRAM_SELF_NAME", ME)
    monkeypatch.setenv("TELEGRAM_SELF_USERNAME", "vlasnyk")
    ba._KEYBOARDS.clear()
    yield
    ba._KEYBOARDS.clear()


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "qb.db")
    init_database(path)
    return path


def _q(db, text="@vlasnyk коли буде звіт?", date_="2026-06-01T10:00:00"):
    return _msg(db, sender="Олена", text=text, date=date_)


def _open(db):
    return [q["transcription_id"] for q in tq.open_questions(db, today=NOW)["questions"]]


def test_mark_removes_question_and_unmark_returns_it(db):
    a, b = _q(db), _q(db, "@vlasnyk а договір підписали?")
    assert sorted(_open(db)) == sorted([a, b])
    tq.mark(db, a, "done")
    assert _open(db) == [b]
    tq.mark(db, b, "muted")
    assert _open(db) == []
    tq.unmark(db, a)
    assert _open(db) == [a]
    with pytest.raises(ValueError):
        tq.mark(db, a, "destroy")
    with pytest.raises(LookupError):
        tq.mark(db, 99999, "done")


def test_questions_numbered_after_tasks_with_two_buttons(db):
    a, b = _q(db), _q(db, "@vlasnyk а договір підписали?")
    data = {"open_questions": tq.open_questions(db, today=NOW),
            "weekly_digest": {"this_week": [{"id": 7, "task": "Задача", "transcription_id": 1}]}}
    item_ids, undo = [], []
    text, _ = pipes_cards.render("❓", data, db_path=db, base_url="http://x", today=date(2026, 6, 10),
                                 words=[], buttons=item_ids, undo_items=undo)
    assert item_ids == [7]                                      # the task keeps number 1
    assert [u["n"] for u in undo] == [2, 3] and {u["ref"] for u in undo} == {a, b}
    assert "\x00" not in text and "<b>2.</b>" in text and "<b>3.</b>" in text
    rows = ba.keyboard(item_ids, undo)["inline_keyboard"]
    assert [r[0]["text"] for r in rows] == ["1 ✅", "2 ✅", "3 ✅"]
    assert rows[1][1]["callback_data"].endswith(":muted")


def test_press_marks_and_undo_restores(db):
    a = _q(db)
    kb = ba.keyboard([], [{"n": 1, "kind": "question", "ref": a}])
    cq = {"id": "c", "data": f"q:1:{a}:done", "from": {"id": 1},
          "message": {"message_id": 5, "chat": {"id": int(CHAT)}, "reply_markup": kb}}
    f = Fake()
    assert ba.handle(cq, db_path=db, transport=f) == "✅ закрито"
    assert _open(db) == []
    rows = json.loads(f.of("editMessageReplyMarkup")[-1]["reply_markup"])["inline_keyboard"]
    assert rows[0][0]["text"] == "1 ✅ закрито" and rows[0][1]["callback_data"] == f"qu:1:{a}"
    ba.handle({**cq, "data": f"qu:1:{a}"}, db_path=db, transport=f)
    assert _open(db) == [a]
    with get_db_connection(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tg_question_marks").fetchone()[0] == 0


def test_without_buttons_no_placeholder_leaks(db):
    _q(db)
    text, _ = pipes_cards.render("❓", {"open_questions": tq.open_questions(db, today=NOW)},
                                 db_path=db, base_url="http://x", today=date(2026, 6, 10), words=[])
    assert "\x00" not in text and re.search(r"^• ", text, re.M)
