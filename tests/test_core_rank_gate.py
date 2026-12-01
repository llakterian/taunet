"""Tests for rank.py scoring and gate.py checklist."""

from taunet.core import connection


def test_score_monotonic_reward(db_env):
    from taunet.core import transaction
    from taunet.core.rank import score_program

    with transaction() as conn:
        c1 = conn.execute("INSERT INTO programs(name, reward_max) VALUES('a',50000)")
        c2 = conn.execute("INSERT INTO programs(name, reward_max) VALUES('b',1000)")
    s_a = score_program(c1.lastrowid, [])
    s_b = score_program(c2.lastrowid, [])
    assert s_a > s_b  # bigger reward scores higher (all else tied)


def test_score_within_bounds(db_env):
    from taunet.core import transaction
    from taunet.core.rank import score_program

    with transaction() as conn:
        c = conn.execute("INSERT INTO programs(name, reward_max) VALUES('x',10_000_000)")
    s = score_program(c.lastrowid, ["smart-contract-arithmetic"])
    assert 0.0 <= s <= 1.0


def test_top_targets_sorted(db_env):
    from taunet.core import transaction
    from taunet.core.rank import top_targets

    with transaction() as conn:
        for name, rm in (("lo", 500), ("hi", 200_000)):
            conn.execute("INSERT INTO programs(name, reward_max) VALUES(?,?)", (name, rm))
    ranked = top_targets([], limit=10)
    scores = [t["score"] for t in ranked]
    assert scores == sorted(scores, reverse=True)


def test_gate_checklist(db_env):
    from taunet.core import transaction
    from taunet.core.gate import GATE_ITEMS, gate_checklist

    with transaction() as conn:
        c = conn.execute("INSERT INTO programs(name) VALUES('acme')")
    checklist = gate_checklist(c.lastrowid)
    assert checklist["program"]["name"] == "acme"
    assert [g["id"] for g in checklist["gate"]] == [
        "in-scope", "no-privileged-role", "unit-check",
        "known-issues-check", "duplicate-check", "terms-check",
    ]
    assert len(GATE_ITEMS) == 6