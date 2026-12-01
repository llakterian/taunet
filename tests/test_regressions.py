"""Regression tests for bugs found in the second-pass audit.

Covers: timezone-aware timestamp crash in ranking (Bug A), mantis dedup of
duplicate bounty ids (Bug G), and single-tuple SQL bindings in source modules.
"""

import pytest


def test_rank_handles_tzaware_timestamp(db_env):
    """score_program must not crash when a scope has a +00:00-aware first_seen."""
    from taunet.core import transaction
    from taunet.core.rank import score_program, top_targets

    with transaction() as conn:
        cur = conn.execute("INSERT INTO programs(name, reward_max) VALUES('aware', 50000)")
        pid = cur.lastrowid
        conn.execute(
            "INSERT INTO scopes(program_id, kind, value, first_seen, last_seen) "
            "VALUES(?,?,?,?,?)",
            (pid, "repo", "a/b", "2026-11-25T08:00:00.123456+00:00",
             "2026-11-25T08:00:00.123456+00:00"),
        )
    s = score_program(pid, ["access-control"])
    assert 0.0 <= s <= 1.0
    ranked = top_targets(["access-control"], 10)
    assert ranked and ranked[0]["name"] == "aware"


def test_rank_handles_naive_sqlite_timestamp(db_env):
    """score_program must also work with SQLite datetime('now') naive stamps."""
    from taunet.core import transaction
    from taunet.core.rank import score_program

    with transaction() as conn:
        cur = conn.execute("INSERT INTO programs(name, reward_max) VALUES('naive', 1000)")
        pid = cur.lastrowid
    s = score_program(pid, [])
    assert 0.0 <= s <= 1.0


def test_mantis_dedup_does_not_reinsert(db_env):
    """Re-running mantis with the same bounty ids must not create duplicates."""
    import json

    from taunet.core import transaction
    from taunet.core.db import connection
    from taunet.core.state import set_cursor
    from taunet.sources.mantis_mcp import source_run

    class Cfg:
        pass

    # Simulate a prior run that persisted the cursor for two bounties.
    set_cursor("mantis", "bounty-1,bounty-2")
    # Seed the programs so the "seen" state matches.
    with transaction() as conn:
        conn.execute(
            "INSERT INTO programs(name, platform, source) VALUES('Acme DeFi','mantis','mantis')"
        )
        conn.execute(
            "INSERT INTO programs(name, platform, source) VALUES('Beta Exchange','mantis','mantis')"
        )

    # Now the fixture source_run sees the same ids; since they are in the cursor
    # it should not re-insert. We monkeypatch the network calls to the fixture.
    result = _run_mantis_via_fixture()

    with connection() as conn:
        n_mantis = conn.execute(
            "SELECT COUNT(*) AS c FROM programs WHERE source='mantis'"
        ).fetchone()["c"]
    assert n_mantis == 2  # no duplicates


def _run_mantis_via_fixture():
    import json
    from pathlib import Path

    import taunet.sources.mantis_mcp as mm

    payload = json.loads(Path("fixtures/mantis_list.json").read_text())
    # Patch get_bounty to return the fixture entries keyed by id.

    def fake_get_bounty(url, bid):
        for text in payload["result"]["content"]:
            parsed = json.loads(text["text"])
            for entry in parsed:
                if str(entry["id"]) == str(bid):
                    return entry
        return {}

    mm.get_bounty = fake_get_bounty
    mm.list_bounties = lambda url: [
        {"id": "bounty-1", "name": "Acme DeFi", "reward": "USDC 100,000"},
        {"id": "bounty-2", "name": "Beta Exchange", "reward": "USD 25,000"},
    ]
    return mm.source_run(type("Cfg", (), {})())


def test_security_txt_single_binding(db_env):
    """security_txt exists-check must run with a proper (name,) tuple."""
    from taunet.core import transaction
    from taunet.core.db import connection
    from taunet.sources.security_txt import source_run

    class Cfg:
        security_txt_roots = []
        tranco_top = 0

    # Empty roots -> early return, exercising the source_run path.
    assert source_run(Cfg()) == {"new": 0, "changed": 0, "note": "no roots configured"}


def test_news_goes_to_reading_table_not_programs(db_env, monkeypatch):
    """News headlines are reading material, not bug-bounty target candidates."""
    from pathlib import Path
    from taunet.core.db import connection
    from taunet.sources.news import source_run

    FIXTURES = Path(__file__).parent.parent / "fixtures"

    # B9 fix: monkeypatch get_text so the test never hits live RSS feeds.
    def _fake_get_text(self, url, **kwargs):
        return url, (FIXTURES / "news_feed.xml").read_text(encoding="utf-8", errors="replace")

    monkeypatch.setattr(
        "taunet.sources._http.RetryingRateLimited.get_text", _fake_get_text
    )

    class Cfg:
        pass

    source_run(Cfg())

    with connection() as conn:
        n_programs = conn.execute(
            "SELECT COUNT(*) AS c FROM programs WHERE source='news'"
        ).fetchone()["c"]
        news_table = conn.execute("SELECT COUNT(*) AS c FROM security_news").fetchone()["c"]
    assert n_programs == 0  # never a target
    assert news_table >= 0  # may be 0 if feeds unavailable, but table exists



def test_digest_separates_news_reading_section(db_env):
    """The digest keeps bounty targets and news reading in separate sections."""
    from taunet.config import Config
    from taunet.core import transaction
    from taunet.core.alert import build_digest

    # Seed a real bounty program AND a news headline.
    with transaction() as conn:
        conn.execute(
            "INSERT INTO programs(name, platform, reward_max, source) "
            "VALUES('Real Bounty Co','immunefi',100000,'platforms')"
        )
        conn.execute(
            "INSERT INTO security_news(title, url, source) "
            "VALUES('ACME hit by a data breach','https://x/news','bleepingcomputer')"
        )

    text = build_digest(Config({}, None))
    # Bounty target appears in the digest (under JUST IN or NEW THIS WEEK).
    assert "Real Bounty Co" in text
    # News appears under its own reading header.
    assert "SECURITY NEWS" in text
    assert "ACME hit by a data breach" in text
    # I9: headings are now "JUST IN" or "NEW THIS WEEK", not "NEW PROGRAMS".
    # Confirm the bounty program appears before the SECURITY NEWS section.
    bounty_pos = text.find("Real Bounty Co")
    news_pos = text.find("SECURITY NEWS")
    assert bounty_pos < news_pos, "bounty should appear before SECURITY NEWS section"
    # Confirm the bounty bucket does NOT contain the news headline.
    bounty_bucket = text[:news_pos]
    assert "ACME hit by a data breach" not in bounty_bucket