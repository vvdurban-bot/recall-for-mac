"""Telegram handles → people (owner 2026-11-09: a task said «@Marko_Bil, @slava_myroshnyk»)."""
import sqlite3

import pytest

from app.db.migrations import init_database
from app.services import commitments as cm


@pytest.fixture
def conn(tmp_path):
    db = str(tmp_path / "h.db")
    init_database(db)
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    c.executescript("""
        INSERT INTO entities (id, type, canonical_name, normalized_name) VALUES
          (1, 'person', 'Марко Біловський', 'марко біловський'),
          (2, 'person', 'Анастасія Гнатюк', 'анастасія гнатюк'),
          (3, 'person', 'Роман', 'роман'),
          (4, 'person', 'В''ячеслав Мирошник', 'в''ячеслав мирошник');
        INSERT INTO entity_aliases (entity_id, alias, normalized_alias) VALUES
          (2, 'Nastia Melnyk', 'nastia melnyk'),
          (4, '@slava_myroshnyk', '@slava_myroshnyk');
        INSERT INTO tg_monitored_chats (chat_id, title, username, chat_type, enabled) VALUES
          (1, 'Marko Bilovskiy', 'Marko_Bil', 'user', 1),
          (2, 'Nastia Melnyk', 'nastia_melnyk', 'user', 1),
          (3, 'Aнастасія Гнатюк', 'nastka_h', 'user', 1),
          (4, 'Роман', 'Coyote777', 'user', 1);
    """)
    c.commit()
    return c


def test_latin_and_cyrillic_spellings_share_a_key():
    assert cm._latin_key("Марко Біловський") == cm._latin_key("Marko Bilovskiy") \
        == cm._latin_key("Marko Bilovskyi")
    assert cm._latin_key("Адам Хоменко") == cm._latin_key("Adam Khomenko")


def test_handle_of_a_personal_chat_becomes_the_persons_alias(conn):
    added = cm._tg_handle_aliases(conn)
    assert added == [("@Marko_Bil", 1)]          # Nastia/Гнатюк: two accounts, one person — skipped;
    # «Роман»: one word fits too many people — skipped


def test_owner_names_shown_instead_of_handles(conn):
    cm._tg_handle_aliases(conn)
    assert cm.display_owner(conn, "@Marko_Bil, @slava_myroshnyk") == \
        "Марко Біловський, В'ячеслав Мирошник"
    assert cm.display_owner(conn, "@unknown_one") is None
    assert cm.display_owner(conn, "Лука") is None
