"""Phase 1: RSS early warning, change events and eligibility gates."""

import json

from taunet.config import Config
from taunet.core.db import connection, transaction
from taunet.core.events import eligibility, normalise_title, record_event, record_snapshot
from taunet.core.rank import score_program
from taunet.sources import feed_watch

RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel>
<title>test</title>
<item>
 <title>New Program \u2014 Intigriti</title>
 <link>https://example.invalid/programs/new-one</link>
 <guid>new-one</guid>
 <pubDate>Mon, 30 Nov 2026 18:52:20 GMT</pubDate>
 <description>intigriti \u00b7 bug bounty</description>
</item>
<item>
 <title>Scope changed: Another Program</title>
 <link>https://example.invalid/programs/another</link>
 <guid>another</guid>
 <pubDate>Sun, 29 Nov 2026 10:00:00 GMT</pubDate>
 <description>+1 added: api.example.com</description>
</item>
</channel></rss>
"""


def test_parse_feed_normalises_titles_and_dates():
    items = feed_watch.parse_feed(RSS)
    assert len(items) == 2
    assert items[0]["title"] == "New Program: Intigriti"
    assert items[0]["published"].startswith("2026-11-30")
    assert items[1]["published"].startswith("2026-11-29")


def test_event_type_mapping():
    items = feed_watch.parse_feed(RSS)
    assert feed_watch._event_type("bountyindex-new", items[0]) == "NEW_PROGRAM"
    assert feed_watch._event_type("bountyindex-changes", items[1]) == "SCOPE_CHANGED"
    assert normalise_title("a \u2014 b \u2013 c") == "a: b c"


def test_snapshot_emits_change_only_when_payload_moves(db_env):
    with transaction() as conn:
        cur = conn.execute("INSERT INTO programs(name) VALUES('p')")
        pid = int(cur.lastrowid)
    assert record_snapshot(pid, "feed", {"a": 1}) == "SNAPSHOT_NEW"
    assert record_snapshot(pid, "feed", {"a": 1}) is None
    assert record_snapshot(pid, "feed", {"a": 2}) == "SNAPSHOT_CHANGED"
    with connection() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM change_feed").fetchone()["n"]
        assert n == 2


def test_eligibility_hard_gates(db_env):
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO programs(name, kyc_required, filing_fee) VALUES('p',1,0)"
        )
        pid = int(cur.lastrowid)
    with connection() as conn:
        row = conn.execute("SELECT * FROM programs WHERE id=?", (pid,)).fetchone()
    ok, reasons = eligibility(row)
    assert not ok and "KYC required" in reasons
    assert score_program(pid, []) == 0.0


def test_feed_watch_inserts_and_dedups(db_env, monkeypatch):
    monkeypatch.setattr(feed_watch, "get_state", lambda key: None)
    monkeypatch.setattr(feed_watch, "set_state", lambda key, value: None)

    calls = {"n": 0}

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def get_text(self, url):
            calls["n"] += 1
            return url, RSS

    monkeypatch.setattr(feed_watch, "RetryingRateLimited", FakeClient)
    result = feed_watch.source_run(Config({}, None))
    assert result["new"] >= 1
    with connection() as conn:
        first = conn.execute("SELECT COUNT(*) AS n FROM feed_items").fetchone()["n"]
        progs = conn.execute(
            "SELECT COUNT(*) AS n FROM programs WHERE source='bountyindex'"
        ).fetchone()["n"]
    assert first >= 2 and progs >= 1

    result = feed_watch.source_run(Config({}, None))
    with connection() as conn:
        second = conn.execute("SELECT COUNT(*) AS n FROM feed_items").fetchone()["n"]
    assert second == first
    assert result["new"] == 0
