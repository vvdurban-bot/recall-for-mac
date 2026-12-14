"""Disk taken by Recall and free space (v66): measured by part, kept per pass, growth, MCP line."""
import time

import pytest

from app.db.migrations import init_database
from app.services import storage_usage as su


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "repo"
    (r / "telegram_media" / "chat").mkdir(parents=True)
    (r / "telegram_media" / "chat" / "p.jpg").write_bytes(b"x" * 100_000)
    (r / "recordings").mkdir()
    (r / "recordings" / "a.mp3").write_bytes(b"x" * 50_000)
    (r / "code.py").write_bytes(b"x" * 10_000)
    models = tmp_path / "models"
    models.mkdir()
    (models / "m.bin").write_bytes(b"x" * 200_000)
    monkeypatch.setattr(su, "_HOME_PARTS", (("models", (models,)),))
    init_database(str(r / "whisper_history.db"))
    return r


def test_measure_splits_recall_into_parts(repo):
    snap = su.measure(str(repo / "whisper_history.db"), repo=repo)
    p = snap["parts"]
    assert p["telegram_media"] >= 100_000 and p["recordings"] >= 50_000
    assert p["models"] >= 200_000 and p["app"] >= 10_000 and p["database"] > 0
    # each file is counted once: the database and the media are not inside «app»
    assert p["app"] < 100_000
    assert snap["recall"] == sum(p.values())
    assert 0 < snap["disk_free"] <= snap["disk_total"]


def test_latest_reports_growth_over_a_day(repo):
    db = str(repo / "whisper_history.db")
    snap = su.measure(db, repo=repo)
    old = dict(snap, ts=time.time() - 2 * 86400, recall=snap["recall"] - 1_000_000)
    su.save(db, old)
    su.save(db, snap)
    s = su.latest(db)
    assert s["recall"] == snap["recall"]
    assert s["growth"]["day"] == 1_000_000 and s["growth"]["week"] is None
    assert s["level"] in ("ok", "warn", "crit")


def test_level_thresholds():
    gb = 1024 ** 3
    assert su.level(100 * gb, 500 * gb) == "ok"
    assert su.level(25 * gb, 500 * gb) == "warn"          # under 30 GB
    assert su.level(40 * gb, 1000 * gb) == "warn"         # under 10 %
    assert su.level(5 * gb, 500 * gb) == "crit"


def test_mcp_notice_before_and_after_a_pass(repo):
    db = str(repo / "whisper_history.db")
    assert "ще не пораховано" in su.mcp_notice(db)
    su.save(db, su.measure(db, repo=repo))
    line = su.mcp_notice(db)
    assert line.startswith("Recall займає") and "На диску вільно" in line


def test_storage_endpoint_without_a_pass_still_shows_free_space(repo):
    from flask import Flask
    from app.blueprints.settings_api import settings_bp
    app = Flask(__name__)
    app.config.update(DATABASE=str(repo / "whisper_history.db"), TESTING=True)
    app.register_blueprint(settings_bp)
    r = app.test_client().get("/api/settings/storage")
    assert r.status_code == 200
    d = r.get_json()
    assert d["disk_total"] > 0 and "level" in d
