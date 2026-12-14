"""Owner filter on the task dashboard (/api/memory/action-items?owner=...).

The dashboard searches by EXACT match, because the value comes from a facet chip. But one and the
same name lives in three places - canonical in the graph, raw in the task and aliases -
and after an entity merge (`entity_dedup merge`) all other spellings of a person move
into the aliases. The archive owner lived as three entities; after merging them into
one, the link `/tasks?owner=Мельник` gave empty with live data.
"""
import sqlite3

import pytest
from flask import Flask

from app.blueprints.memory import memory_bp
from app.db.migrations import init_database


@pytest.fixture
def client(tmp_path):
    db = str(tmp_path / "tasks.db")
    init_database(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO transcriptions (id, source_type, source_name, meeting_date, created_at) "
        "VALUES (1, 'recording', 'Зустріч', '2026-05-14', '2026-05-14 10:00:00')")
    conn.execute(
        "INSERT INTO entities (id, type, canonical_name, normalized_name) "
        "VALUES (1, 'person', 'Андрій', 'андрій')")
    conn.execute(
        "INSERT INTO entities (id, type, canonical_name, normalized_name) "
        "VALUES (2, 'person', 'Юлія', 'юлія')")
    conn.executemany(
        "INSERT INTO entity_aliases (entity_id, alias, normalized_alias) VALUES (?, ?, ?)",
        [(1, "Мельник", "мельник"),
         (1, "@johndoe", "@johndoe"),
         (2, "Julia", "julia")])
    conn.executemany(
        "INSERT INTO action_items (transcription_id, task, owner_name, owner_entity_id, status) "
        "VALUES (1, ?, ?, ?, 'open')",
        [("Задача власника", "Ви", 1),
         ("Друга задача власника", "Andrii Melnyk", 1),
         ("Задача Юлії", "Julia Bondarenko", 2),
         ("Задача без сутності", "Павло", None)])
    conn.commit()
    conn.close()

    app = Flask(__name__)
    app.config["DATABASE"] = db
    app.register_blueprint(memory_bp)
    return app.test_client()


def _tasks(client, owner):
    r = client.get("/api/memory/action-items?owner=%s" % owner)
    assert r.status_code == 200
    return {a["task"] for a in r.get_json()["action_items"]}


OWNER_TASKS = {"Задача власника", "Друга задача власника"}


def test_canonical_name_finds_owner_tasks(client):
    """A facet chip is the entity's canonical name."""
    assert _tasks(client, "Андрій") == OWNER_TASKS


def test_alias_finds_the_same_tasks(client):
    """After an entity merge the remaining spellings live as aliases - and must work."""
    assert _tasks(client, "Мельник") == OWNER_TASKS
    assert _tasks(client, "@johndoe") == OWNER_TASKS


def test_alias_lookup_ignores_case_in_cyrillic(client):
    """The key is computed by `enrichment._normalize`, not by SQL LOWER() (which does not fold Cyrillic)."""
    assert _tasks(client, "мельник") == OWNER_TASKS
    assert _tasks(client, "  Мельник  ") == OWNER_TASKS


def test_unlinked_task_matches_by_its_own_name(client):
    """A task without an entity lives under the chip of its raw name - and is searched by it."""
    assert _tasks(client, "Павло") == {"Задача без сутності"}


def test_raw_name_of_linked_task_is_not_a_separate_filter(client):
    """The raw name of a linked task is NOT a filter: otherwise the list would be longer than the chip.

    «Andrii Melnyk» is how the task was named in the text, but it lives under
    the chip «Андрій». If the raw name filtered too, tasks of foreign chips
    would land under the chip (a task that sounds like «Юлія» but is linked to the entity «Юля»),
    and the number on the chip would stop equalling the list length. For free text
    there is the MCP tool `list_action_items`.
    """
    assert _tasks(client, "Andrii Melnyk") == set()


def test_filter_stays_exact_and_does_not_leak(client):
    """Exact match: foreign tasks are not mixed in, a substring does not fire."""
    assert _tasks(client, "Юлія") == {"Задача Юлії"}
    assert _tasks(client, "Андр") == set()          # a substring is not a match
    assert _tasks(client, "Julia") == {"Задача Юлії"}   # an alias of the entity «Юлія»


def test_owner_facet_counts_unchanged_by_filter(client):
    """The owner facet is counted without itself - chips show full totals."""
    r = client.get("/api/memory/action-items?owner=Мельник")
    owners = {o["owner"]: o["n"] for o in r.get_json()["owners"]}
    assert owners == {"Андрій": 2, "Юлія": 1, "Павло": 1}


@pytest.mark.parametrize("owner", ["Андрій", "Мельник", "Юлія", "Павло"])
def test_chip_number_equals_list_length(client, owner):
    """Dashboard contract: clicked a chip with number N - saw exactly N rows."""
    data = client.get("/api/memory/action-items?owner=%s" % owner).get_json()
    chip = {o["owner"]: o["n"] for o in data["owners"]}
    canonical = {"Мельник": "Андрій"}.get(owner, owner)
    assert len(data["action_items"]) == chip[canonical]


def test_owner_me_filters_to_the_archive_owner(client, monkeypatch):
    from app.services import task_proposals
    monkeypatch.setattr(task_proposals, "owner_names", lambda _db: ["Андрій Мельник", "Андрій"])
    data = client.get("/api/memory/action-items?owner=me").get_json()
    assert data["self_owner"] == "Андрій Мельник"
    everyone = client.get("/api/memory/action-items").get_json()
    assert everyone["self_owner"] is None
    named = client.get("/api/memory/action-items?owner=" + "Андрій Мельник").get_json()
    assert [a["id"] for a in data["action_items"]] == [a["id"] for a in named["action_items"]]


def test_owner_me_without_a_known_owner_shows_everyone(client, monkeypatch):
    from app.services import task_proposals
    monkeypatch.setattr(task_proposals, "owner_names", lambda _db: [])
    data = client.get("/api/memory/action-items?owner=me").get_json()
    everyone = client.get("/api/memory/action-items").get_json()
    assert data["self_owner"] is None
    assert len(data["action_items"]) == len(everyone["action_items"])


def test_status_counts_follow_the_owner_but_not_the_status(client, tmp_path):
    conn = sqlite3.connect(str(tmp_path / "tasks.db"))
    conn.executemany(
        "INSERT INTO action_items (transcription_id, task, owner_name, owner_entity_id, status, dup_of) "
        "VALUES (1, ?, 'Андрій', 1, ?, ?)",
        [("Виконана", "done", None), ("Стара", "legacy", None), ("Повтор", "done", 1)])
    conn.commit()
    conn.close()
    open_tasks = client.get("/api/memory/action-items?owner=Андрій").get_json()["status_counts"]
    done_view = client.get("/api/memory/action-items?owner=Андрій&status=done").get_json()["status_counts"]
    assert open_tasks == done_view, "the chips do not depend on the open status"
    everyone = client.get("/api/memory/action-items").get_json()["status_counts"]
    assert open_tasks["done"] == 1, "a hidden repeat is not counted"
    assert open_tasks["legacy"] == 1
    assert open_tasks["all"] == open_tasks["open"] + 1, "`all` leaves the archive out"
    assert everyone["open"] > open_tasks["open"]


def test_stats_task_count_equals_the_list_the_page_opens_on(client, tmp_path, monkeypatch):
    from app.services import task_proposals
    monkeypatch.setattr(task_proposals, "owner_names", lambda _db: ["Андрій"])
    conn = sqlite3.connect(str(tmp_path / "tasks.db"))
    conn.execute("INSERT INTO transcriptions (id, source_type, source_name, deleted_at) "
                 "VALUES (2, 'recording', 'Видалена', '2026-05-15 10:00:00')")
    conn.executemany(
        "INSERT INTO action_items (transcription_id, task, owner_name, owner_entity_id, status, dup_of) "
        "VALUES (?, ?, 'Андрій', 1, 'open', ?)",
        [(1, "Прихований повтор", 1), (2, "Із видаленого запису", None)])
    conn.commit()
    conn.close()
    stats = client.get("/api/memory/stats").get_json()
    page = client.get("/api/memory/action-items?owner=me").get_json()
    assert stats["tasks_open_own"] == page["status_counts"]["open"] == len(page["action_items"])
    assert stats["action_items"]["open"] > stats["tasks_open_own"], "repeats are in the raw count"


def test_patch_sets_and_clears_a_task_direction(client, tmp_path):
    conn = sqlite3.connect(str(tmp_path / "tasks.db"))
    cid = conn.execute("INSERT INTO categories (name, slug) VALUES ('Work', 'w')").lastrowid
    conn.commit()
    conn.close()
    item = client.get("/api/memory/action-items").get_json()["action_items"][0]["id"]
    url = f"/api/memory/action-items/{item}"
    assert client.patch(url, json={"action": "edit", "category_id": cid}).status_code == 200
    sorted_rows = client.get(f"/api/memory/action-items?category_id={cid}").get_json()["action_items"]
    assert [(a["id"], a["category_id"]) for a in sorted_rows] == [(item, cid)]
    assert client.patch(url, json={"action": "edit", "category_id": "Work"}).status_code == 400
    assert client.patch(url, json={"action": "edit", "category_id": None}).status_code == 200
    assert client.get(f"/api/memory/action-items?category_id={cid}").get_json()["action_items"] == []


def test_setting_a_record_direction_shows_its_tasks_under_that_direction(client, tmp_path):
    conn = sqlite3.connect(str(tmp_path / "tasks.db"))
    cid = conn.execute("INSERT INTO categories (name, slug) VALUES ('Work', 'w')").lastrowid
    conn.commit()
    conn.close()
    assert client.patch("/api/memory/transcriptions/1/category",
                        json={"category_id": cid}).status_code == 200
    data = client.get(f"/api/memory/action-items?category_id={cid}").get_json()
    assert data["action_items"] and all(a["category_id"] == cid for a in data["action_items"])
    assert data["category_counts"].get("none", 0) == 0
