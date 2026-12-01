"""Regression tests for the Phase 0 unblock fixes."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from taunet.cli import cmd_programs
from taunet.config import DEFAULT_CONFIG, Config, load_config
from taunet.core.alert import _recent_source_alerts
from taunet.core.db import get_state, transaction
from taunet.core.registry import _maybe_quarantine

UTC = timezone.utc


def test_env_file_is_read_without_overriding_real_env(monkeypatch):
    monkeypatch.delenv("TAUNET_TEST_KEY", raising=False)
    env_file = Path(__file__).resolve().parent.parent / ".env"
    original = env_file.read_text(encoding="utf-8") if env_file.is_file() else None
    try:
        env_file.write_text("TAUNET_TEST_KEY=from-file\n", encoding="utf-8")
        import importlib
        import taunet.config as cfgmod
        importlib.reload(cfgmod)
        assert cfgmod.Config._env("TAUNET_TEST_KEY") == "from-file"
        monkeypatch.setenv("TAUNET_TEST_KEY", "from-shell")
        assert cfgmod.Config._env("TAUNET_TEST_KEY") == "from-shell"
    finally:
        if original is None:
            env_file.unlink(missing_ok=True)
        else:
            env_file.write_text(original, encoding="utf-8")
        importlib.reload(cfgmod)


def test_default_config_path_points_at_a_real_file():
    assert Path(DEFAULT_CONFIG).is_file(), DEFAULT_CONFIG
    cfg = load_config()
    assert "ai-agents-mcp" in cfg.profile_tags


def test_config_accepts_both_tag_spellings(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    legacy = tmp_path / "legacy.toml"
    legacy.write_text(
        '[profile]\ntag=["legacy-tag"]\n'
        '[telegram]\ntoken_env="TELEGRAM_BOT_TOKEN"\n',
        encoding="utf-8",
    )
    cfg = load_config(str(legacy))
    assert cfg.profile_tags == ["legacy-tag"]
    assert cfg.telegram_bot_token == "tok"

    canonical = tmp_path / "canonical.toml"
    canonical.write_text(
        '[profile]\ntags=["new-tag"]\n'
        '[telegram]\nbot_token_env="TELEGRAM_BOT_TOKEN"\n',
        encoding="utf-8",
    )
    cfg = load_config(str(canonical))
    assert cfg.profile_tags == ["new-tag"]
    assert cfg.telegram_bot_token == "tok"


def test_programs_since_window_filters(db_env, capsys):
    with transaction() as conn:
        conn.execute("INSERT INTO programs(name, added_at) VALUES('old','2020-01-01')")
        conn.execute("INSERT INTO programs(name, added_at) VALUES('fresh',datetime('now'))")
    cfg = Config({}, None)
    cmd_programs(cfg, SimpleNamespace(new=False, since=7, show_all=False))
    out = capsys.readouterr().out
    assert "fresh" in out
    assert "old" not in out

    cmd_programs(cfg, SimpleNamespace(new=False, since=7, show_all=True))
    out = capsys.readouterr().out
    assert "fresh" in out and "old" in out


def test_telegram_links_are_explicit_html():
    from taunet.core.alert import _telegram_html

    out = _telegram_html("policy: https://example.com/a?x=1&y=2 <b>raw</b>")
    assert '<a href="https://example.com/a?x=1&amp;y=2">' in out
    assert "&lt;b&gt;raw&lt;/b&gt;" in out


def test_degradation_alerts_age_out_of_the_digest(db_env):
    with transaction() as conn:
        conn.execute(
            "INSERT INTO alerts(type,payload_json,channel,created_at) "
            "VALUES('SOURCE_DEGRADED','{\"module\":\"old\"}','digest',datetime('now','-30 days'))"
        )
        conn.execute(
            "INSERT INTO alerts(type,payload_json,channel,created_at) "
            "VALUES('SOURCE_DEGRADED','{\"module\":\"new\"}','digest',datetime('now'))"
        )
    since = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    rows = _recent_source_alerts(since)
    assert len(rows) == 1
    assert "new" in rows[0]["payload_json"]


def test_quarantine_counts_unsent_degradations(db_env):
    with transaction() as conn:
        for _ in range(3):
            conn.execute(
                "INSERT INTO alerts(type,payload_json,channel) VALUES(?,?,'digest')",
                ("SOURCE_DEGRADED", json.dumps({"module": "broken"})),
            )
    _maybe_quarantine("broken", Config({}, None))
    assert get_state("quarantine:broken")
