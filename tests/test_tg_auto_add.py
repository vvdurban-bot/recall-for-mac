"""Which new Telegram chats Recall starts following on its own (owner 2026-11-09).

A person's chat — yes; a group — only if the owner wrote there; channels, bots — never.
The public big public news group (strangers' comments) must not be added.
"""
import asyncio
from types import SimpleNamespace

import telegram_listener as tl


class _Client:
    def __init__(self, own=()):
        self.own = list(own)
        self.calls = 0

    async def get_messages(self, chat, from_user=None, limit=None):
        self.calls += 1
        assert from_user == "me"
        return self.own


def _v(chat, cid=1, mine=False, own=()):
    client = _Client(own)
    return asyncio.run(tl._auto_add_verdict(client, chat, cid, mine)), client.calls


def test_a_persons_chat_is_added():
    assert _v(SimpleNamespace(first_name="Олег"))[0] == "add"


def test_a_group_without_the_owner_is_not_added():
    news = SimpleNamespace(megagroup=True, username="bignews_chat")
    assert _v(news) == ("no_owner_message", 1)


def test_a_group_the_owner_wrote_in_is_added():
    group = SimpleNamespace(megagroup=True)
    assert _v(group, own=[object()])[0] == "add"
    assert _v(group, mine=True) == ("add", 0)          # his own message: no request needed


def test_channels_and_bots_are_skipped():
    assert _v(SimpleNamespace(broadcast=True))[0] == "skip"
    assert _v(SimpleNamespace(first_name="Bot", bot=True))[0] == "skip"
    assert _v(SimpleNamespace(first_name="Telegram"), cid=777000)[0] == "skip"
