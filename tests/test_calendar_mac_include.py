"""macOS Calendar filter: subscriptions are skipped unless named in CALENDAR_MAC_INCLUDE."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone

from app.services import calendar_ics


def _ev(uid, calendar, kind):
    return {"uid": uid, "occurrence_key": "k", "start": "2026-11-06T11:00:00Z",
            "end": "2026-11-06T12:00:00Z", "all_day": False, "title": uid, "calendar": calendar,
            "kind": kind, "attendees": [], "status": "confirmed"}


def _run(monkeypatch, include):
    rows = [_ev("work", "STT", "subscription"), _ev("f1", "Better F1 Calendar", "subscription"),
            _ev("bday", "Birthdays", "birthday"), _ev("team", "me@x", "caldav"),
            _ev("hol", "Свята в Україні", "caldav")]
    monkeypatch.setattr("app.services.recording.mac_audio.helper_path", lambda: "/bin/true")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=json.dumps(rows), stderr=""))
    monkeypatch.setenv("CALENDAR_MAC_EXCLUDE", "Свята в Україні")
    monkeypatch.setenv("CALENDAR_MAC_INCLUDE", include)
    now = datetime(2026, 11, 6, tzinfo=timezone.utc)
    return sorted(e["uid"] for e in calendar_ics.mac_occurrences(now, now))


def test_subscriptions_skipped_by_default(monkeypatch):
    assert _run(monkeypatch, "") == ["team"]


def test_named_subscription_kept(monkeypatch):
    assert _run(monkeypatch, " stt ") == ["team", "work"]
