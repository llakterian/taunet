"""Integration-style tests: digest golden format, dedup, mantis unpacking."""

import pytest


def test_mantis_list_unpack(fixture):
    import json

    from taunet.sources.mantis_mcp import _text_result

    result = json.loads(fixture("mantis_list.json"))
    bounties = _text_result(result)
    assert isinstance(bounties, list) and bounties
    assert bounties[0]["id"] == "bounty-1"


def test_digest_header_golden(db_env):
    from taunet.config import Config
    from taunet.core.alert import build_digest

    cfg = Config({}, None)
    text = build_digest(cfg)
    lines = text.strip().splitlines()
    assert lines[0].startswith("TAUNET ")
    assert "| 0 new programs, 0 scope changes" in lines[0]


def test_digest_lists_new_program(db_env):
    from taunet.config import Config
    from taunet.core import transaction
    from taunet.core.alert import build_digest

    with transaction() as conn:
        conn.execute(
            "INSERT INTO programs(name, platform, reward_max, source) "
            "VALUES('Acme DeFi','immunefi',50000,'manual')"
        )
    cfg = Config({}, None)
    text = build_digest(cfg)
    assert "Acme DeFi" in text
    assert "TAUNET" in text


def test_run_complete_alert_and_mark_sent(db_env):
    from taunet.core.db import record_alert, connection, transaction

    with transaction() as conn:
        record_alert("SOURCE_DEGRADED", {"module": "x", "detail": "layout"}, "digest")

    from taunet.core.alert import mark_sent

    n = mark_sent(type_="SOURCE_DEGRADED")
    assert n >= 1
    # Row is now sent; a second mark_sent clears none.
    assert mark_sent(type_="SOURCE_DEGRADED") == 0


def test_program_import_from_csv(db_env):
    import types

    from taunet.config import Config
    from taunet.cli import cmd_import
    from taunet.core import connection
    from tests.conftest import FIXTURES

    cfg = Config({}, None)
    args = types.SimpleNamespace(file=str(FIXTURES / "programs.csv"))
    assert cmd_import(cfg, args) == 0
    with connection() as conn:
        rows = conn.execute("SELECT name, source FROM programs ORDER BY name").fetchall()
    names = [r["name"] for r in rows]
    assert "Acme DeFi" in names
    assert "Gamma Lending" in names
    source = {r["name"]: r["source"] for r in rows}
    assert source.get("Acme DeFi") == "manual"
    assert source.get("Beta Exchange") == "manual"