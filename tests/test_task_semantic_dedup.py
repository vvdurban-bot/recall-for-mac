"""Repeats worded differently: embedding candidates + Claude verdicts (owner 2026-11-08).
Offline: a fake embedding (vectors per task text) and a fake Claude."""
from __future__ import annotations

import json
import sqlite3

import pytest

from app.db.migrations import init_database
from app.services import task_semantic_dedup as sd

VEC = {
    "Watch the video referenced by Tom": [1, 0, 0],
    "Переглянути відео, надіслане Томом": [0.99, 0.14, 0],
    "Провести зустріч з Євгеном о 11:00": [0, 1, 0],
    "Провести зустріч з Володимиром о 11:00": [0, 0.99, 0.14],
    "Купити хліб": [0, 0, 1],
}


def fake_embed(texts):
    return [VEC[t.removeprefix("query: ")] for t in texts]


class _B:
    def __init__(self, t):
        self.type, self.text = "text", t


class FakeClient:
    def __init__(self):
        self.calls = 0

    @property
    def messages(self):
        return self

    def create(self, **kw):
        self.calls += 1
        listing = kw["messages"][0]["content"]
        same = [int(line.split(".")[0]) for line in listing.splitlines()
                if line[:1].isdigit() and "video" in line]
        return type("R", (), {"content": [_B(json.dumps({"same": same}))]})()


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "t.db")
    init_database(path)
    c = sqlite3.connect(path)
    c.execute("INSERT INTO transcriptions (id, source_type, source_name, meeting_date) "
              "VALUES (1, 'email', 'лист', '2026-02-01'), (2, 'email', 'лист 2', '2026-02-03')")
    c.execute("UPDATE transcriptions SET mail_account_id = 2, mail_thread_key = '<t@x>'")
    rows = [(1, "Watch the video referenced by Tom", 1), (2, "Переглянути відео, надіслане Томом", 2),
            (1, "Провести зустріч з Євгеном о 11:00", None), (2, "Провести зустріч з Володимиром о 11:00", None),
            (1, "Купити хліб", None)]
    for tid, task, cat in rows:
        c.execute("INSERT INTO action_items (transcription_id, task, owner_name, status, category_id) "
                  "VALUES (?, ?, 'Я', 'open', ?)", (tid, task, cat))
    c.commit()
    c.close()
    return path


def _items(db):
    c = sqlite3.connect(db)
    try:
        return {t: (d, cat) for t, d, cat in c.execute(
            "SELECT task, dup_of, category_id FROM action_items")}
    finally:
        c.close()


def test_claude_decides_and_the_verdict_is_paid_once(db):
    client = FakeClient()
    res = sd.run(db, embed=fake_embed, client=client)
    assert res["candidates"] == 2 and res["judged"] == 2 and res["marked"] == 1
    items = _items(db)
    kept_id = 2                                   # newer letter is kept
    assert items["Watch the video referenced by Tom"][0] == kept_id
    assert items["Переглянути відео, надіслане Томом"] == (None, 2)
    assert items["Провести зустріч з Євгеном о 11:00"][0] is None     # Claude: different
    assert items["Провести зустріч з Володимиром о 11:00"][0] is None
    again = sd.run(db, embed=fake_embed, client=client)
    assert again["judged"] == 0 and client.calls == 1               # no second payment


def test_a_failed_batch_is_not_remembered(db):
    class Down:
        @property
        def messages(self):
            return self

        def create(self, **kw):
            raise RuntimeError("offline")

    res = sd.run(db, embed=fake_embed, client=Down())
    assert res["judged"] == 0 and res["marked"] == 0
    assert sd._known(db) == {}
