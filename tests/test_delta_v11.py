"""Acceptance tests for the Delta Specification v1.1."""

from pathlib import Path

from taunet.config import Researcher, load_researcher
from taunet.core.classify import reachability, reward_class
from taunet.core.events import clause_hits, diff_summary, first_seen_summary
from taunet.core.gate import mechanical_checks
from taunet.core.payterms import parse_pay_terms, terms_flag
from taunet.core.rank import score_program

CYRILLIC = "Приморский край"
ARABIC = "أبوظبي"
CJK = "東京"


def test_unicode_survives_store_and_render(db_env):
    """A Cyrillic, Arabic and CJK vendor name must come back out intact."""
    from taunet.core import transaction
    from taunet.core.events import record_snapshot

    with transaction() as conn:
        cur = conn.execute("INSERT INTO programs(name, platform) VALUES(?, 'test')",
                           (CYRILLIC,))
        pid = int(cur.lastrowid)
    payload = {"vendor": CYRILLIC, "city": ARABIC, "region": CJK,
               "maxBountyRub": 30000}
    record_snapshot(pid, "bountyindex_enrich", payload)

    from taunet.core.db import connection
    with connection() as conn:
        row = conn.execute(
            "SELECT payload_json FROM snapshots WHERE program_id=? AND source=?",
            (pid, "bountyindex_enrich"),
        ).fetchone()
    assert row is not None
    assert CYRILLIC in row["payload_json"]
    assert ARABIC in row["payload_json"]
    assert CJK in row["payload_json"]
    assert "\\u" not in row["payload_json"]

    import json
    text = json.dumps({"vendor": CYRILLIC}, ensure_ascii=False)
    assert CYRILLIC in text


def test_change_feed_is_human_readable(db_env):
    from taunet.core import transaction
    from taunet.core.events import record_snapshot

    with transaction() as conn:
        cur = conn.execute("INSERT INTO programs(name) VALUES('metric')")
        pid = int(cur.lastrowid)
    record_snapshot(pid, "bountyindex_enrich", {"max_bounty": 1000, "kyc": False})
    record_snapshot(pid, "bountyindex_enrich", {"max_bounty": 2000, "kyc": True})

    from taunet.core.db import connection
    with connection() as conn:
        row = conn.execute(
            "SELECT detail FROM change_feed WHERE program_id=? ORDER BY id DESC",
            (pid,),
        ).fetchone()
    assert row is not None
    detail = row["detail"]
    assert "top reward: 1000 to 2000" in detail
    assert "KYC required: no to yes" in detail
    assert "{" not in detail


def test_first_snapshot_is_a_summary_not_json():
    line = first_seen_summary({"vendor": CYRILLIC, "maxBountyRub": 30000})
    assert line.startswith("first snapshot:")
    assert CYRILLIC in line
    assert "{" not in line


def test_gate_id_appears_once_in_digest(db_env):
    from taunet.config import Config
    from taunet.core import transaction
    from taunet.core.alert import build_digest

    with transaction() as conn:
        conn.execute(
            "INSERT INTO programs(name, platform, policy_url, reward_max, "
            "reward_class, added_at) VALUES('Acme','immunefi','https://x.test',"
            "50000,'PAID',datetime('now'))"
        )
    text = build_digest(Config({}, None), since_days=2)
    assert "gate: gate:" not in text
    assert "gate: " in text


def test_window_labels_on_every_count(db_env):
    from taunet.config import Config
    from taunet.core.alert import build_digest

    text = build_digest(Config({}, None), since_days=7)
    assert "programs new in last 7d" in text
    assert "scope changes in last 7d" in text


def test_zero_reward_never_sits_under_a_paid_heading(db_env):
    from taunet.config import Config
    from taunet.core import transaction
    from taunet.core.alert import build_digest

    with transaction() as conn:
        conn.execute(
            "INSERT INTO programs(name, platform, reward_max, reward_class, "
            "verification, added_at) VALUES('VDP only','intigriti',0,'VDP',"
            "'verified',datetime('now'))"
        )
        conn.execute(
            "INSERT INTO programs(name, platform, reward_max, reward_class, "
            "verification, added_at) VALUES('Paid thing','immunefi',30000,"
            "'PAID','verified',datetime('now'))"
        )
    text = build_digest(Config({}, None), since_days=2)
    paid_block = text.split("PAID, NEW IN LAST 2d")[-1]
    vdp_start = text.find("VDP, DISCLOSURE ONLY")
    unknown_start = text.find("CLASS UNKNOWN")
    assert vdp_start > text.find("PAID, NEW IN LAST 2d")
    assert "VDP only" not in text[text.find("PAID, NEW IN LAST 2d"):vdp_start]
    assert "VDP only" in text[vdp_start:]
    if unknown_start > 0:
        assert "Paid thing" not in text[unknown_start:]
    assert "Paid thing" in paid_block


def test_reward_class_rules():
    assert reward_class(30000, "verified") == "PAID"
    assert reward_class(0, "verified") == "VDP"
    assert reward_class(30000, "unverified") == "UNKNOWN"


def test_reachability_uses_the_researcher_profile():
    kenya = Researcher({"profile": {"jurisdiction": "KE",
                                    "payment_rails": ["crypto", "eft_ke", "mpesa"]}})
    assert reachability("RUB", "standoff", None, kenya) == "RESTRICTED"
    usd = Researcher({"profile": {"jurisdiction": "KE",
                                  "payment_rails": ["crypto"]}})
    # a dollar payout is bankable in Kenya
    assert reachability("USD", "hackerone", None, usd) == "REACHABLE"
    yen = Researcher({"profile": {"jurisdiction": "KE",
                                  "payment_rails": ["eft_ke"]}})
    assert reachability("JPY", "hackerone", None, yen) == "UNKNOWN"
    us_profile = Researcher({"profile": {"jurisdiction": "US",
                                        "payment_rails": ["crypto"]}})
    assert reachability("USD", "hackerone", None, us_profile) == "REACHABLE"
    listed = Researcher({"profile": {"jurisdiction": "XX",
                                     "reachable_platforms": ["standoff"]}})
    assert reachability("RUB", "standoff", None, listed) == "REACHABLE"


def test_profile_file_switches_badges_without_ingest(db_env, monkeypatch):
    """Editing researcher.toml must change the class, not the data."""
    from taunet.core import transaction
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO programs(name, platform, reward_max, reward_currency, "
            "verification) VALUES('Standoff Rub thing','standoff',30000,'RUB',"
            "'enriched')"
        )
        pid = int(cur.lastrowid)
    cases = (("KE", "RESTRICTED"), ("XX", "RESTRICTED"))
    for jurisdiction, expect in cases:
        monkeypatch.setenv("TAUNET_RESEARCHER_CONFIG",
                           str(_write_profile(jurisdiction)))
        prof = load_researcher()
        from taunet.core.db import connection
        with connection() as conn:
            row = conn.execute(
                "SELECT platform, reward_currency, verification FROM programs "
                "WHERE id=?", (pid,)
            ).fetchone()
        assert reachability(row["reward_currency"], row["platform"], None,
                           prof, 30000) == expect
    # an unknown profile with no stated rail stays UNKNOWN, never RESTRICTED
    monkeypatch.setenv("TAUNET_RESEARCHER_CONFIG",
                       str(_write_profile("XX", "[]")))
    blank = load_researcher()
    assert reachability("RUB", "standoff", None, blank, 30000) == "UNKNOWN"


def _write_profile(jurisdiction: str, rails: str = '["crypto"]') -> Path:
    path = Path("/tmp/opencode/taunet_researcher_test.toml")
    path.write_text(
        '[profile]\njurisdiction = "%s"\npayment_rails = %s\n'
        % (jurisdiction, rails),
        encoding="utf-8",
    )
    return path


def test_launch_and_indexed_are_separate(db_env):
    from taunet.core import transaction
    from taunet.core.db import connection

    with transaction() as conn:
        conn.execute(
            "INSERT INTO programs(name, launch_date, added_at, first_indexed_at) "
            "VALUES('Backfill','2026-11-19T10:00:00',datetime('now'),"
            "datetime('now'))"
        )
    from taunet.core.rank import freshness_basis, _days_since_newest
    with connection() as conn:
        row = conn.execute(
            "SELECT id, launch_date, first_indexed_at FROM programs LIMIT 1"
        ).fetchone()
    assert row["launch_date"].startswith("2026-11-19")
    assert row["first_indexed_at"].startswith("2026-12-01")
    basis, _raw = freshness_basis(row["id"])
    assert basis == "launch"
    # a twelve day old launch must not read as fresh
    assert _days_since_newest(row["id"]) > 1


def test_unverified_cannot_out_rank_verified(db_env):
    from taunet.core import transaction
    with transaction() as conn:
        a = conn.execute(
            "INSERT INTO programs(name, platform, reward_max, verification, "
            "launch_date) VALUES('Verified','immunefi',30000,'verified',"
            "datetime('now'))"
        )
        b = conn.execute(
            "INSERT INTO programs(name, platform, reward_max, verification, "
            "launch_date) VALUES('Unverified','immunefi',30000,'unverified',"
            "datetime('now'))"
        )
    verified = score_program(int(a.lastrowid), ["smart-contract-arithmetic"])
    unverified = score_program(int(b.lastrowid), ["smart-contract-arithmetic"])
    assert verified > unverified
    assert unverified <= 0.5


def test_restricted_payout_penalised_not_hidden(db_env, monkeypatch):
    from taunet.core import transaction
    monkeypatch.setenv("TAUNET_RESEARCHER_CONFIG", str(_write_profile("KE")))
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO programs(name, platform, reward_max, reward_currency, "
            "verification, payment_reachability) VALUES('Rub','standoff',"
            "30000,'RUB','verified','RESTRICTED')"
        )
        sib = conn.execute(
            "INSERT INTO programs(name, platform, reward_max, reward_currency, "
            "verification, payment_reachability) VALUES('Usd','standoff',"
            "30000,'USD','verified','REACHABLE')"
        )
    restricted = score_program(int(cur.lastrowid), [])
    reachable = score_program(int(sib.lastrowid), [])
    assert restricted < reachable
    assert restricted > 0


def test_policy_version_and_clause_alert(db_env):
    from taunet.core import transaction
    from taunet.sources.policy_archive import store_version

    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO programs(name, policy_url) VALUES('relay',"
            "'https://docs.relay.link/security/bounties')"
        )
        pid = int(cur.lastrowid)

    first = store_version(pid, "https://docs.relay.link/x", {
        "url": "https://docs.relay.link/x",
        "body": "We pay for all valid reports. Rewards range from $500 to $5000.",
        "jsonld_modified": "2026-11-17T09:00:00.000Z",
    })
    assert first["stored"] and first["changed_terms"] is None

    second = store_version(pid, "https://docs.relay.link/x", {
        "url": "https://docs.relay.link/x",
        "body": "Previously known issues and duplicates are excluded. "
                "KYC is required before payout. Rewards range from $500 to $5000.",
        "jsonld_modified": "2026-11-20T10:30:05.187Z",
    })
    assert second["stored"]
    assert second["changed_terms"] is not None
    assert "previously known" in second["changed_terms"]
    assert "duplicate" in second["changed_terms"]

    from taunet.core.db import connection
    with connection() as conn:
        rows = conn.execute(
            "SELECT jsonld_modified FROM policy_versions WHERE program_id=? "
            "ORDER BY id", (pid,)).fetchall()
    assert [r["jsonld_modified"] for r in rows] == [
        "2026-11-17T09:00:00.000Z", "2026-11-20T10:30:05.187Z"]

    repeat = store_version(pid, "https://docs.relay.link/x", {
        "url": "https://docs.relay.link/x",
        "body": "Previously known issues and duplicates are excluded. "
                "KYC is required before payout. Rewards range from $500 to $5000.",
        "jsonld_modified": "2026-11-20T10:30:05.187Z",
    })
    assert repeat["stored"] is False  # an unchanged page stores nothing


def test_clause_hits_only_new_terms():
    before = "Report valid issues. Duplicates are not paid."
    after = "Report valid issues. Duplicates are not paid. Previously known issues are excluded."
    assert clause_hits(before, after) == ["previously known"]
    assert clause_hits(after, before) == []


def test_payment_terms_and_flags():
    terms = parse_pay_terms(
        "Payout is in our governance token with vesting, no stated schedule. "
        "KYC and a W-8BEN are required. We reply within 48 hours. "
        "There is no appeal process.")
    assert terms["kyc_required"] == 1
    assert terms["payout_asset"] == "governance_token"
    assert terms["response_sla"] == "48 hours"
    assert terms["dispute_process"] == 0  # the text rules an appeal out
    assert terms_flag(terms, "immunefi") == "TERMS_INCOMPLETE"

    stable = parse_pay_terms("Paid in USDC within 10 business days. "
                             "You can appeal any decision.")
    assert stable["payout_asset"] == "stable"
    assert stable["dispute_process"] == 1
    assert terms_flag(stable, "immunefi") is None


def test_gate_blocks_privileged_poc():
    checks = mechanical_checks(
        "vm.prank(OWNER); registry.grantRole(ROLE, attacker);", None)
    assert checks["verdict"] == "BLOCK"
    assert "no-privileged-role" in [
        k for k, v in checks["checks"].items() if v == "BLOCK"]


def test_gate_blocks_arithmetic_without_unit_identity():
    checks = mechanical_checks(
        "assert(usdcAmount > 0); // no unit identity, two samples", None)
    assert checks["checks"]["unit-check"] == "BLOCK"
    assert "unit identity" in checks["reasons"][0]

    good = mechanical_checks(
        "assert(notional * price == size); for 10 samples;", None)
    assert good["checks"]["unit-check"] == "PASS"


def test_gate_warns_on_unchecked_known_issues():
    checks = mechanical_checks("plain text", "https://x.test/known-issues")
    assert checks["checks"]["known-issues-check"] == "WARN"
    assert "known issues page not checked" in checks["reasons"]
    cleared = mechanical_checks("plain text", "https://x.test/known-issues",
                                known_issues_checked=True)
    assert cleared["checks"]["known-issues-check"] == "PASS"


def test_existing_rows_survive_migration(db_env):
    """Migration is additive: rows, scopes and change feed all stay."""
    from taunet.core import transaction
    with transaction() as conn:
        cur = conn.execute("INSERT INTO programs(name) VALUES('keep me')")
        pid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO scopes(program_id, kind, value) VALUES(?, 'domain',"
            "'keep.example')", (pid,))
        conn.execute(
            "INSERT INTO change_feed(program_id, source, event_type, detail) "
            "VALUES(?, 'feed_watch', 'NEW_PROGRAM', 'first news')", (pid,))

    from taunet.core.db import init_db
    init_db()

    from taunet.core.db import connection
    with connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM scopes").fetchone()["n"] == 1
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM change_feed").fetchone()["n"] == 1
        names = conn.execute("SELECT name FROM programs").fetchone()["name"]
        assert names == "keep me"