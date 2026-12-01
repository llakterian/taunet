"""Tests for the registry run_module wrapper (fail-loud / fail-safe behavior)."""

from taunet.core import connection, transaction


def test_run_module_success_records_ok(db_env):
    from taunet.core.registry import run_module

    # Register a trivial source under a throwaway name.
    from taunet.core.registry import source

    @source("_test_trivial")
    def _trivial(cfg):
        return {"new": 1, "changed": 2}

    counts = run_module("_test_trivial", None)
    assert counts == {"new": 1, "changed": 2}
    with connection() as conn:
        row = conn.execute("SELECT module,status FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "ok"
    assert row["module"] == "_test_trivial"


def test_run_module_source_degraded_alerts_not_crash(db_env):
    # Trigger SourceDegraded; must not raise, must alert, status 'degraded'.
    from taunet.core.registry import source, run_module, SourceDegraded

    @source("_test_degraded")
    def _degraded(cfg):
        raise SourceDegraded("layout changed")

    counts = run_module("_test_degraded", None)
    assert counts == {}
    with connection() as conn:
        degraded = conn.execute(
            "SELECT payload_json FROM alerts WHERE type='SOURCE_DEGRADED'"
        ).fetchone()
        run_row = conn.execute("SELECT status FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    assert degraded is not None
    assert run_row["status"] == "degraded"