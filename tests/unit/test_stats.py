"""stats must stay in SQLite on the default path and count non-deleted messages."""

from __future__ import annotations

import json
import sqlite3

import pytest

from mailctl.engine import commands_reads
from mailctl.engine.commands_reads import STATS_CATEGORY_NAMES, cmd_stats
from mailctl.engine import load  # noqa: F401 - registers every command
from mailctl.engine.registry import COMMANDS
from mailctl.paths import stats_emlx_cache_path


def _run(*argv: str):
    return COMMANDS["stats"](["stats", *argv])


def _named_category_total(payload: dict) -> int:
    return sum(int(payload["categories"][name]) for name in STATS_CATEGORY_NAMES)


def _index(mail_env):
    return mail_env / "MailData" / "Envelope Index"


def test_stats_named_categories_match_non_deleted(mail_env):
    payload = _run("--json")
    assert payload["status"] == "ok"
    assert payload["messages"]["total"] == 17
    assert payload["messages"]["deleted"] == 1
    non_deleted = payload["messages"]["total"] - payload["messages"]["deleted"]
    assert _named_category_total(payload) == non_deleted == 16
    cats = payload["categories"]
    assert cats["primary"] == 3
    assert cats["transactions"] == 2
    assert cats["updates"] == 0
    assert cats["promotions"] == 0
    assert cats["uncategorized"] == 11
    assert cats["byCode"]["0"] == 3
    assert cats["byCode"]["1"] == 2
    assert cats["byCode"]["null"] == 11
    assert payload["roles"]["inbox"] == 12
    assert payload["roles"]["trash"] == 1
    assert sum(item["messages"] for item in payload["accounts"]) == payload["messages"]["total"]


def test_stats_counts_messages_not_global_data_rows(mail_env):
    conn = sqlite3.connect(_index(mail_env))
    conn.execute(
        "INSERT INTO message_global_data(message_id, message_id_header, model_category) "
        "VALUES (999999, '<orphan-global@example.test>', 0)"
    )
    conn.execute(
        "UPDATE message_global_data SET model_category = 0 WHERE ROWID = "
        "(SELECT global_message_id FROM messages WHERE ROWID = 7)"
    )
    conn.commit()
    conn.close()
    payload = _run()
    assert payload["categories"]["primary"] == 3
    assert _named_category_total(payload) == 16
    assert payload["categories"]["byCode"]["0"] == 3


def test_stats_unknown_category_code_is_uncategorized(mail_env):
    conn = sqlite3.connect(_index(mail_env))
    conn.execute(
        "UPDATE message_global_data SET model_category = 9 WHERE ROWID = "
        "(SELECT global_message_id FROM messages WHERE ROWID = 2)"
    )
    conn.commit()
    conn.close()
    payload = _run()
    assert payload["categories"]["byCode"]["9"] == 1
    assert payload["categories"]["byCode"]["null"] == 10
    assert payload["categories"]["uncategorized"] == 11
    assert _named_category_total(payload) == 16


def test_stats_default_path_does_not_walk(mail_env, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("os.walk must not run on the default stats path")

    monkeypatch.setattr(commands_reads.os, "walk", boom)
    payload = cmd_stats(["--json"])
    assert payload["emlx"]["cached"] is False
    assert payload["emlx"]["full"] is None
    assert payload["emlx"]["partial"] is None
    assert payload["emlx"]["other"] is None
    assert payload["emlx"]["partialRatio"] is None
    assert "MAILCTL_STATS_EMLX" in payload["emlx"]["hint"]


def test_stats_emlx_cache_hit(mail_env, monkeypatch):
    cache = {
        "writeGeneration": 42,
        "mailRoot": str(mail_env),
        "full": 10,
        "partial": 20,
        "other": 1,
        "partialRatio": 2.0 / 3.0,
    }
    path = stats_emlx_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache), encoding="utf-8")

    def boom(*_args, **_kwargs):
        raise AssertionError("os.walk must not run on an emlx cache hit")

    monkeypatch.setattr(commands_reads.os, "walk", boom)
    payload = _run()
    assert payload["emlx"] == {
        "cached": True,
        "full": 10,
        "partial": 20,
        "other": 1,
        "partialRatio": pytest.approx(2.0 / 3.0),
    }


def test_stats_emlx_cache_miss_on_generation_change(mail_env):
    path = stats_emlx_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "writeGeneration": 1,
                "mailRoot": str(mail_env),
                "full": 99,
                "partial": 1,
                "other": 0,
                "partialRatio": 0.01,
            }
        ),
        encoding="utf-8",
    )
    payload = _run()
    assert payload["emlx"]["cached"] is False
    assert payload["emlx"]["full"] is None


def test_stats_emlx_refresh_when_env_set(mail_env, monkeypatch):
    monkeypatch.setenv("MAILCTL_STATS_EMLX", "1")
    payload = _run()
    assert payload["emlx"]["cached"] is True
    assert payload["emlx"]["full"] == 6
    assert payload["emlx"]["partial"] == 1
    assert payload["emlx"]["other"] == 0
    assert payload["emlx"]["partialRatio"] == pytest.approx(1 / 7)
    cache_path = stats_emlx_cache_path()
    assert cache_path == mail_env.parent / "support" / "stats-emlx.json"
    assert cache_path.is_file()
    stored = json.loads(cache_path.read_text(encoding="utf-8"))
    assert stored["writeGeneration"] == 42
    assert stored["mailRoot"] == str(mail_env)
    assert "Mail" not in cache_path.parts

    walks = {"n": 0}
    real_walk = commands_reads._walk_emlx

    def counted(path):
        walks["n"] += 1
        return real_walk(path)

    monkeypatch.setattr(commands_reads, "_walk_emlx", counted)
    again = _run()
    assert walks["n"] == 0
    assert again["emlx"]["full"] == 6


def test_stats_emlx_cache_path_honors_support_dir(mail_env, monkeypatch):
    monkeypatch.setenv("MAILCTL_SUPPORT_DIR", str(mail_env.parent / "other-support"))
    path = stats_emlx_cache_path()
    assert path.name == "stats-emlx.json"
    assert path.parent.name == "other-support"
