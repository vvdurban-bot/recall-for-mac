"""Every Claude answer is written to claude_usage (v65) — plain and streamed alike."""
import json
import sqlite3

import httpx2
import pytest

from app.db.migrations import init_database
from app.services import claude_usage, pricing


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "u.db")
    init_database(path)
    claude_usage.configure(path)
    yield path
    claude_usage.configure(None)


def _rows(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM claude_usage ORDER BY id")]
    finally:
        conn.close()


def _json_answer(request):
    assert request.headers.get("accept-encoding") == "identity"
    return httpx2.Response(200, json={
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 200,
                  "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})


def _sse_answer(request):
    events = [
        ("message_start", {"type": "message_start", "message": {
            "id": "msg_2", "type": "message", "role": "assistant", "model": "claude-opus-5",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 2000, "output_tokens": 1,
                      "cache_read_input_tokens": 10000, "cache_creation_input_tokens": 0}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": "hi"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta",
                           "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 500}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    body = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()
    # Arrives in pieces, unread — as from the network.
    return httpx2.Response(200, stream=_Chunks([body[i:i + 97] for i in range(0, len(body), 97)]),
                           headers={"content-type": "text/event-stream"})


class _Chunks(httpx2.SyncByteStream):
    def __init__(self, parts):
        self._parts = parts

    def __iter__(self):
        yield from self._parts


def _client(handler):
    return claude_usage.make_client(api_key="sk-ant-test", max_retries=0,
                                    transport=httpx2.MockTransport(handler))


def test_plain_answer_is_written_with_its_feature_and_price(db):
    _client(_json_answer).messages.create(
        model="claude-haiku-5-5", max_tokens=10, messages=[{"role": "user", "content": "x"}])
    [r] = _rows(db)
    assert r["model"] == "claude-haiku-5-5"
    assert (r["input_tokens"], r["output_tokens"]) == (1000, 200)
    assert r["feature"] == "test_claude_usage"
    assert r["purpose"].startswith("test_claude_usage.test_plain_answer")
    assert r["cost_usd"] == pytest.approx((1000 * 0.10 + 200 * 0.50) / 1e6)


def test_streamed_answer_takes_input_from_start_and_output_from_delta(db):
    with _client(_sse_answer).messages.stream(
            model="claude-opus-5", max_tokens=10,
            messages=[{"role": "user", "content": "x"}]) as stream:
        assert stream.get_final_message().content[0].text == "hi"
    [r] = _rows(db)
    assert r["model"] == "claude-opus-5"
    assert (r["input_tokens"], r["output_tokens"], r["cache_read_tokens"]) == (2000, 500, 10000)
    assert r["cost_usd"] == pytest.approx((2000 * 5 + 10000 * 0.5 + 500 * 25) / 1e6)


def test_error_answer_writes_nothing_and_still_raises(db):
    import anthropic
    client = _client(lambda req: httpx2.Response(
        400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "no"}}))
    with pytest.raises(anthropic.BadRequestError):
        client.messages.create(model="claude-haiku-5-5", max_tokens=10,
                               messages=[{"role": "user", "content": "x"}])
    assert _rows(db) == []


def test_without_a_db_nothing_is_written_and_the_answer_arrives(tmp_path):
    claude_usage.configure(None)          # under pytest with no DB set: no rows anywhere
    msg = _client(_json_answer).messages.create(
        model="claude-haiku-5-5", max_tokens=10, messages=[{"role": "user", "content": "x"}])
    assert msg.content[0].text == "ok"


def test_summary_counts_today_month_and_features(db):
    claude_usage.record("claude-haiku-5-5", {"input_tokens": 10_000, "output_tokens": 0},
                        "tg_tasks", "tg_tasks.run")
    claude_usage.record("claude-unknown-9", {"input_tokens": 5, "output_tokens": 5}, "rag")
    s = claude_usage.summary(db)
    assert s["today"]["calls"] == 2 and s["month"]["calls"] == 2
    assert s["today"]["unpriced"] == 1
    assert s["by_feature"][0]["feature"] == "tg_tasks"
    assert s["today"]["usd"] == pytest.approx(0.001, abs=1e-4)


def test_call_cost_rules():
    assert pricing.call_cost("claude-unknown-9", {"input_tokens": 1}) is None
    # a dated id takes its base row
    assert pricing.call_cost("claude-haiku-4-5-20251001", {"output_tokens": 1_000_000}) == 5.0
    # Haiku 5.5 over 100K prompt tokens: $0.50 / $2.50
    assert pricing.call_cost("claude-haiku-5-5", {"input_tokens": 200_000}) == pytest.approx(0.1)
    # Opus 5.5 cache reads at 0.05×, writes at 1.25×
    assert pricing.call_cost("claude-opus-5-5", {"cache_read_input_tokens": 1_000_000,
                                                  "cache_creation_input_tokens": 1_000_000}) \
        == pytest.approx(0.2 + 5.0)
