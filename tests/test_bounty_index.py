"""Tests for the bounty_index source (ProjectDiscovery paying-programs feed)."""

from taunet.core import connection


def test_parse_index_filters_paying_only():
    from pathlib import Path

    from taunet.sources.bounty_index import parse_index

    body = Path("fixtures/bounty_index.json").read_text()
    programs = parse_index(body)

    names = {p["name"] for p in programs}
    assert "ExamplePay" in names       # bounty: true -> kept
    assert "WildOnly" in names         # bounty: true even with only wildcard scope
    assert "NoBounty" not in names     # bounty: false -> filtered out
    # ExamplePay domains captured, wildcard domains dropped
    ep = next(p for p in programs if p["name"] == "ExamplePay")
    assert "pay.example.com" in ep["domains"]
    assert "api.example.com" in ep["domains"]
    # Wildcard-only domains are stripped from the scope list.
    wo = next(p for p in programs if p["name"] == "WildOnly")
    assert wo["domains"] == []


def test_parse_index_rejects_non_json():
    import pytest

    from taunet.core.registry import SourceDegraded
    from taunet.sources.bounty_index import parse_index

    with pytest.raises(SourceDegraded):
        parse_index("<html>not json</html>")


def test_bounty_index_loads_programs_and_scopes(db_env):
    from types import SimpleNamespace
    from unittest.mock import patch

    from taunet.sources.bounty_index import source_run

    body = open("fixtures/bounty_index.json").read()

    class FakeClient:
        def get_text(self, url, **kw):
            return "https://raw/…", body

    cfg = SimpleNamespace()
    # Force cache miss, then fake the fetch.
    from taunet.core.state import set_state
    set_state("bounty_index:last_success", "")

    with patch("taunet.sources.bounty_index.RetryingRateLimited", lambda *a, **k: FakeClient()):
        result = source_run(cfg)

    with connection() as conn:
        progs = conn.execute(
            "SELECT name, source FROM programs WHERE source='bounty_index'"
        ).fetchall()
        scopes = conn.execute(
            "SELECT kind, value FROM scopes WHERE kind='domain'"
        ).fetchall()

    assert result["new"] == 2  # ExamplePay + WildOnly (both pay)
    assert {p["name"] for p in progs} == {"ExamplePay", "WildOnly"}
    scope_vals = {s["value"] for s in scopes}
    assert "pay.example.com" in scope_vals
    assert "api.example.com" in scope_vals
    # Wildcard handled: no literal '*' domain mode is stored in scopes.
    assert not any("*" in v for v in scope_vals)


def test_bounty_index_does_not_duplicate_existing(db_env):
    """A program already in programs (from another source) is reused, not re-added."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from taunet.core.db import connection, transaction
    from taunet.sources.bounty_index import source_run

    body = open("fixtures/bounty_index.json").read()

    class FakeClient:
        def get_text(self, url, **kw):
            return "https://raw/...", body

    # Seed ExamplePay under a manual source so the index entry already exists.
    with transaction() as conn:
        conn.execute(
            "INSERT INTO programs(name, platform, source) VALUES('ExamplePay','manual','manual')"
        )

    from taunet.core.state import set_state

    set_state("bounty_index:last_success", "")
    with patch("taunet.sources.bounty_index.RetryingRateLimited", lambda *a, **k: FakeClient()):
        result = source_run(SimpleNamespace())

    with connection() as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS c FROM programs WHERE name='ExamplePay'"
        ).fetchone()["c"]
    assert n == 1          # not duplicated
    assert result["new"] == 1  # only WildOnly was genuinely new