"""What every call to Claude cost (owner 2026-11-09: «скільки Recall витратив на Claude?»).

Before this only some features kept a price (`ask_log`, `pipe_runs`); the big background
jobs — Telegram tasks, mail, nightly passes — kept none. Now every Claude client Recall
makes (:func:`make_client`) reads the ``usage`` of each answer on its way through the HTTP
layer and writes one row to ``claude_usage`` (v65): when, which model, tokens, $ and which
feature asked. Nothing at the ~40 call sites had to change, streamed and plain answers alike.

* **Which feature** — taken from the Python stack at the moment of the request: the
  innermost Recall module that is not plumbing (`text_polishing`, retries) names the
  feature («tg_tasks», «rag», «enrichment»…); ``purpose`` keeps the exact module.function.
* **Never in the way** — a failed parse or a locked DB loses one row, never the answer.
* **Tests** — nothing is written under pytest unless a test sets a DB with :func:`configure`.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_REPO = str(Path(__file__).resolve().parents[2])
_DB_PATH: Optional[str] = None
_CAP = 4 * 1024 * 1024          # bytes of one answer kept for parsing (usage sits at the ends)
_PLUMBING_MODULES = {"claude_usage", "claude_retry"}
_HELPER_FUNCS = {"_do", "<lambda>", "_stream_with_retry", "call_with_retry", "_call", "_once",
                 "_attempt", "<genexpr>", "<listcomp>"}
# Modules that only carry a call for someone else: the feature is the caller.
_CARRIERS = {"text_polishing", "svc_llm"}


def configure(db_path: Optional[str]) -> None:
    """Where rows go (the app sets its DB on start; tests may point at a temp DB)."""
    global _DB_PATH
    _DB_PATH = os.path.abspath(db_path) if db_path else None


def _db_path() -> Optional[str]:
    if _DB_PATH:
        return _DB_PATH
    if "pytest" in sys.modules:
        return None
    default = os.path.join(_REPO, "whisper_history.db")
    return default if os.path.exists(default) else None


def _caller() -> tuple[str, str]:
    """(feature, module.function) of the Recall code that asked Claude."""
    frame = sys._getframe(1)
    chain: list[tuple[str, str]] = []
    while frame is not None and len(chain) < 12:
        fn = frame.f_code.co_filename
        if fn.startswith(_REPO) and "/.venv/" not in fn and "site-packages" not in fn:
            mod = os.path.splitext(os.path.basename(fn))[0]
            if mod not in _PLUMBING_MODULES and frame.f_code.co_name not in _HELPER_FUNCS:
                chain.append((mod, frame.f_code.co_name))
        frame = frame.f_back
    if not chain:
        return "other", ""
    purpose = f"{chain[0][0]}.{chain[0][1]}"
    for mod, _ in chain:
        if mod not in _CARRIERS:
            return mod, purpose
    return purpose, purpose            # text_polishing called directly: the function is the feature


def _parse(body: bytes, content_type: str) -> tuple[str, dict]:
    """(model, usage) from a JSON answer or an SSE stream (message_start + message_delta)."""
    text = body.decode("utf-8", "replace")
    if "event-stream" not in content_type:
        obj = json.loads(text)
        return obj.get("model") or "", obj.get("usage") or {}
    model, usage = "", {}
    for line in text.splitlines():
        if not line.startswith("data:") or '"usage"' not in line:
            continue
        try:
            ev = json.loads(line[5:].strip())
        except ValueError:
            continue
        part = {}
        if ev.get("type") == "message_start":
            msg = ev.get("message") or {}
            model = msg.get("model") or model
            part = msg.get("usage") or {}
        elif ev.get("type") == "message_delta":
            part = ev.get("usage") or {}
        for k, v in part.items():               # the delta repeats totals: keep the largest
            if isinstance(v, int):
                usage[k] = max(usage.get(k, 0), v)
            elif isinstance(v, dict):
                usage[k] = v
    return model, usage


def record(model: str, usage: dict, feature: str, purpose: str = "",
           db_path: Optional[str] = None) -> None:
    from app.services import pricing
    db = db_path or _db_path()
    if not db or not usage:
        return
    cost = pricing.call_cost(model, usage)
    now = time.time()
    try:
        from app.db.connection import get_db_connection
        with get_db_connection(db) as conn:
            conn.execute(
                "INSERT INTO claude_usage (ts, day, model, feature, purpose, input_tokens, "
                "output_tokens, cache_read_tokens, cache_write_tokens, cost_usd) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (now, datetime.fromtimestamp(now).strftime("%Y-%m-%d"), model, feature, purpose,
                 int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0),
                 int(usage.get("cache_read_input_tokens") or 0),
                 int(usage.get("cache_creation_input_tokens") or 0), cost))
            conn.commit()
    except Exception as e:  # noqa: BLE001 — losing one row must never cost the answer
        logger.warning("[claude_usage] row not written: %s", e)


def _is_messages(request) -> bool:
    return request.method == "POST" and request.url.path.rstrip("/") == "/v1/messages"


def _on_request(request) -> None:
    if _is_messages(request):
        # Plain bytes, so the body can be read as it passes (no gzip to undo).
        request.headers["Accept-Encoding"] = "identity"
        request.extensions = {**request.extensions, "recall_caller": _caller()}


def _on_response(response) -> None:
    request = response.request
    if not _is_messages(request) or response.status_code != 200:
        return
    import httpx2
    feature, purpose = request.extensions.get("recall_caller") or _caller()
    ctype = response.headers.get("content-type", "")

    def _done(body: bytes) -> None:
        try:
            model, usage = _parse(body, ctype)
            record(model, usage, feature, purpose)
        except Exception as e:  # noqa: BLE001
            logger.warning("[claude_usage] answer not parsed: %s", e)

    if response.is_stream_consumed:     # a body handed over whole (already read)
        _done(response.content)
        return
    inner = response.stream

    class _Tee(httpx2.SyncByteStream):
        def __init__(self):
            self._buf = bytearray()
            self._done = False

        def __iter__(self):
            for chunk in inner:
                if len(self._buf) < _CAP:
                    self._buf += chunk
                yield chunk

        def close(self):
            try:
                inner.close()
            finally:
                if not self._done:
                    self._done = True
                    _done(bytes(self._buf))

    response.stream = _Tee()


def make_client(*, transport=None, **kwargs):
    """``anthropic.Anthropic(**kwargs)`` whose every answer is written to ``claude_usage``.
    ``transport`` — an httpx2 transport for tests; by default the SDK's own."""
    import anthropic
    extra = {"transport": transport} if transport is not None else {}
    http = anthropic.DefaultHttpxClient(event_hooks={"request": [_on_request],
                                                     "response": [_on_response]}, **extra)
    return anthropic.Anthropic(http_client=http, **kwargs)


# ---------------------------------------------------------------- the Settings summary

def summary(db_path: str, *, today: Optional[str] = None) -> dict:
    """Today / this month / everything, by feature and model for the month."""
    from app.db.connection import get_db_connection
    today = today or datetime.now().strftime("%Y-%m-%d")
    month = today[:7]
    with get_db_connection(db_path) as conn:
        def total(where: str, args=()) -> dict:
            r = conn.execute(
                "SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) usd, "
                "SUM(cost_usd IS NULL) unpriced FROM claude_usage " + where, args).fetchone()
            return {"calls": r["n"], "usd": round(r["usd"], 4), "unpriced": r["unpriced"] or 0}

        out = {"today": total("WHERE day = ?", (today,)),
               "month": total("WHERE substr(day,1,7) = ?", (month,)),
               "all": total(""),
               "since": (conn.execute("SELECT MIN(day) d FROM claude_usage").fetchone()["d"])}
        out["by_feature"] = [dict(r) for r in conn.execute(
            "SELECT feature, COUNT(*) calls, ROUND(COALESCE(SUM(cost_usd),0),4) usd "
            "FROM claude_usage WHERE substr(day,1,7) = ? GROUP BY feature ORDER BY usd DESC, "
            "calls DESC", (month,))]
        out["by_model"] = [dict(r) for r in conn.execute(
            "SELECT model, COUNT(*) calls, ROUND(COALESCE(SUM(cost_usd),0),4) usd "
            "FROM claude_usage WHERE substr(day,1,7) = ? GROUP BY model ORDER BY usd DESC",
            (month,))]
        out["days"] = [dict(r) for r in conn.execute(
            "SELECT day, COUNT(*) calls, ROUND(COALESCE(SUM(cost_usd),0),4) usd FROM claude_usage "
            "WHERE day >= date(?, '-13 days') GROUP BY day ORDER BY day", (today,))]
    return out
