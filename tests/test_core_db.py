"""Core unit tests: db schema, state cursors, diff reconciliation, dedup."""

import pytest


def test_schema_created(db_env):
    from taunet.core.db import connection

    with connection() as conn:
        tables = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    for expected in (
        "programs", "scopes", "scope_changes", "policies",
        "secret_hits", "alerts", "runs", "state",
    ):
        assert expected in tables


def test_state_roundtrip(db_env):
    from taunet.core.state import get_cursor, set_cursor

    assert get_cursor("mymod") is None
    set_cursor("mymod", "abc123")
    assert get_cursor("mymod") == "abc123"


def test_reconcile_scopes_new_and_removed(db_env):
    from taunet.core import transaction
    from taunet.core.db import connection
    from taunet.core.diff import reconcile_scopes

    with transaction() as conn:
        cur = conn.execute("INSERT INTO programs(name) VALUES('acme')")
        pid = cur.lastrowid
        conn.execute(
            "INSERT INTO scopes(program_id,kind,value) VALUES(?,?,?)",
            (pid, "repo", "acme/old-repo"),
        )

    result = reconcile_scopes(
        pid,
        [{"kind": "repo", "value": "acme/new-repo"}, {"kind": "repo", "value": "acme/still-there"}],
        evidence_url="https://acme/scope",
    )
    assert result["new"] == 2

    with connection() as conn:
        scope_changes = conn.execute(
            "SELECT change_type FROM scope_changes ORDER BY change_type"
        ).fetchall()
    types = [r["change_type"] for r in scope_changes]
    assert "removed" in types  # acme/old-repo no longer present
    assert types.count("new") == 2


def test_reconcile_does_not_duplicate(db_env):
    from taunet.core import transaction
    from taunet.core.diff import reconcile_scopes

    with transaction() as conn:
        cur = conn.execute("INSERT INTO programs(name) VALUES('beta')")
        pid = cur.lastrowid

    reconcile_scopes(pid, [{"kind": "repo", "value": "beta/r1"}])
    # Run again: same scope present -> not a new change.
    second = reconcile_scopes(pid, [{"kind": "repo", "value": "beta/r1"}])
    assert second["new"] == 0
    assert second["changed"] == 0


def test_alert_insert_and_entity_cases(db_env):
    from taunet.core import record_alert, connection

    record_alert("GATE_CHECK", {"program": 1}, channel="digest")
    with connection() as conn:
        row = conn.execute("SELECT type, channel FROM alerts").fetchone()
    assert row["type"] == "GATE_CHECK"
    assert row["channel"] == "digest"