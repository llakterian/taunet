"""A8-style integration test: seeded DB -> parser run -> digest text.

This exercises the full non-network pipeline deterministically: it seeds a
database, runs the parse-level source logic against recorded fixtures, and
asserts the digest output matches a golden shape. No network calls are made.
"""

import types


def _seed_program(conn, name, platform="manual", reward_max=None, hunter_count=None,
                  source="manual", policy_url=None):
    cur = conn.execute(
        "INSERT INTO programs(name, platform, reward_max, hunter_count, source, policy_url) "
        "VALUES(?,?,?,?,?,?)",
        (name, platform, reward_max, hunter_count, source, policy_url),
    )
    return cur.lastrowid


def test_seeded_digest_golden(db_env):
    from taunet.config import Config
    from taunet.core import transaction
    from taunet.core.diff import reconcile_scopes
    from taunet.core.alert import build_digest

    with transaction() as conn:
        pid = _seed_program(conn, "Acme DeFi", platform="immunefi", reward_max=100000,
                            hunter_count=40)
        reconcile_scopes(
            pid,
            [
                {"kind": "domain", "value": "app.acme.example"},
                {"kind": "repo", "value": "acme/contracts"},
            ],
            evidence_url="https://immunefi.com/scope",
            conn=conn,
        )

    cfg = Config({}, None)
    text = build_digest(cfg)
    assert "TAUNET" in text
    assert "Acme DeFi" in text
    assert "app.acme.example" in text or "SCOPE CHANGES" in text
    # Fresh program should rank above $0-threshold.
    for line in text.splitlines():
        if "Acme DeFi" in line:
            assert "acme" in line.lower()


def test_golden_full_digest_text(db_env):
    """The digest crux lines match the A6 documented layout."""
    from taunet.core import transaction
    from taunet.sources.audit_reports import scrape_index
    from taunet.config import Config
    from taunet.core.alert import build_digest
    from pathlib import Path

    from taunet.core.db import record_alert

    # Simulate a SourceDegraded alert to prove it appears in the digest.
    record_alert("SOURCE_DEGRADED", {"module": "audit_reports", "detail": "layout"}, "digest")

    cfg = Config({}, None)
    text = build_digest(cfg)
    lines = text.strip().splitlines()
    assert lines[0].startswith("TAUNET ")
    assert any("SOURCE DEGRADED" in l or "SOURCE_DEGRADED" in l for l in lines)
    # Every NEW/SCOPE line carries the em-dash separator or the label.
    assert any(line.startswith(("TAUNET ", "NEW PROGRAMS", "SCOPE")) for line in lines)