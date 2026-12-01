"""Ranking with a passivity first, verification second ordering.

Score components, after the eligibility gate:

  0.35 freshness (blend of age decay and 14-day scope momentum)
  0.20 log10(reward + 1) / 6
  0.20 fit(tag overlap with the researcher profile)
  0.15 low competition
  0.10 scope growth

Verification is a ceiling, not a component: an unverified row cannot out-rank a
verified row of equal freshness and payout. A restricted payout is a penalty,
never a filter.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

from ..config import Researcher, load_researcher
from .db import connection
from .events import eligibility

UTC = timezone.utc

W_FRESH = 0.35
W_REWARD = 0.20
W_FIT = 0.20
W_COMP = 0.15
W_GROWTH = 0.10

_SHRINK_MULTIPLIER = 0.5

#: Hard ceiling for rows whose policy page we have not read. Any verified row
#: that matches on freshness and payout scores above this.
UNVERIFIED_CEILING = 0.5
#: Hard ceiling for rows where the page was read but the platform URL is not
#: the company's own.
POLICY_READ_CEILING = 0.75

#: Fixed demotion applied to unverified rows, after the ceiling.
_UNVERIFIED_STEP = 0.05


def _freshness(days: float) -> float:
    return max(0.0, 1.0 - days / 60.0)


def _momentum(program_id: int) -> float:
    with connection() as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM scope_changes sc "
            "JOIN scopes s ON s.id = sc.scope_id "
            "WHERE s.program_id = ? AND sc.change_type = 'new' "
            "AND sc.detected_at >= date('now', '-14 days')",
            (program_id,),
        ).fetchone()
    return min(1.0, (n["n"] if n else 0) / 5.0)


def _freshness_composite(program_id: int, days: float) -> float:
    return 0.6 * _freshness(days) + 0.4 * _momentum(program_id)


def _reward_log(reward_max: int) -> float:
    return math.log10(max(0, reward_max) + 1) / 6.0


def _fit(tags: list[str], profile_tags: list[str]) -> float:
    if not tags:
        return 0.0
    return min(1.0, sum(1 for t in tags if t in profile_tags) / 3.0)


def _competition(hunter_count) -> float:
    if hunter_count is None:
        return 0.3
    return max(0.0, 1.0 - hunter_count / 500.0)


def _to_dt(raw):
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def freshness_basis(program_id: int) -> tuple[str, str | None]:
    """Which timestamp the freshness figure is built from.

    Upstream launch dates win. Without one the row is freshly indexed, not
    freshly launched, and the caller must say so.
    """
    with connection() as conn:
        row = conn.execute(
            "SELECT launch_date, added_at FROM programs WHERE id=?", (program_id,)
        ).fetchone()
    if not row:
        return ("indexed", None)
    if row["launch_date"]:
        return ("launch", row["launch_date"])
    return ("indexed", row["added_at"])


def _days_since(raw) -> float:
    dt = _to_dt(raw)
    if dt is None:
        return 999.0
    now = datetime.now(UTC).replace(tzinfo=None)
    return max(0.0, (now - dt).total_seconds() / 86400.0)


def _days_since_newest(program_id: int) -> float:
    """Age from the upstream launch date, else from first index."""
    _basis, raw = freshness_basis(program_id)
    return _days_since(raw)


def _tags_for(program_id: int) -> list[str]:
    with connection() as conn:
        row = conn.execute(
            "SELECT tags FROM programs WHERE id=?", (program_id,)
        ).fetchone()
    if row is None or not row["tags"]:
        return []
    return [t.strip() for t in row["tags"].split(",") if t.strip()]


def score_program(program_id: int, profile_tags: list[str],
                  researcher: "Researcher | None" = None) -> float:
    researcher = researcher or load_researcher()
    with connection() as conn:
        row = conn.execute("SELECT * FROM programs WHERE id=?", (program_id,)).fetchone()
    if row is None:
        return 0.0
    ok, _reasons = eligibility(row)
    if not ok:
        return 0.0
    keys = row.keys()
    days = _days_since_newest(program_id)
    tags = _tags_for(program_id)
    reward = row["reward_max"] or 0
    score = (
        W_FRESH * _freshness_composite(program_id, days)
        + W_REWARD * _reward_log(reward)
        + W_FIT * _fit(tags, profile_tags)
        + W_COMP * _competition(row["hunter_count"])
        + W_GROWTH * _momentum(program_id)
    )
    score = round(min(1.0, max(0.0, score)), 3)
    verification = row["verification"] if "verification" in keys else "verified"
    if verification == "unverified":
        ceiling = min(UNVERIFIED_CEILING, researcher.unverified_ceiling)
    elif verification == "enriched":
        ceiling = min(POLICY_READ_CEILING, researcher.unverified_ceiling)
    else:
        ceiling = 1.0
    if score > ceiling:
        score = ceiling
    if verification == "unverified":
        # A demotion step on top of the ceiling, so an unverified row never
        # out-ranks a verified row that matches on freshness and payout.
        score = round(max(0.0, score - _UNVERIFIED_STEP), 3)
    if "payment_reachability" in keys and row["payment_reachability"] == "RESTRICTED":
        score = round(score * researcher.reachability_penalty, 3)
    if row["scope_shrinking"]:
        score = round(score * _SHRINK_MULTIPLIER, 3)
    return score


def top_targets(profile_tags: list[str], limit: int = 10,
                researcher: "Researcher | None" = None) -> list[dict]:
    researcher = researcher or load_researcher()
    with connection() as conn:
        rows = conn.execute("SELECT * FROM programs ORDER BY id").fetchall()
    ranked = []
    for r in rows:
        basis, _raw = freshness_basis(r["id"])
        ranked.append(
            {
                "id": r["id"],
                "name": r["name"],
                "reward_max": r["reward_max"],
                "reward_currency": r["reward_currency"],
                "reward_class": r["reward_class"] if "reward_class" in r.keys() else "UNKNOWN",
                "verification": r["verification"] if "verification" in r.keys() else "verified",
                "payment_reachability": (
                    r["payment_reachability"]
                    if "payment_reachability" in r.keys() else "UNKNOWN"
                ),
                "hunter_count": r["hunter_count"],
                "scope_shrinking": bool(r["scope_shrinking"]),
                "score": score_program(r["id"], profile_tags, researcher),
                "freshness_days": round(_days_since_newest(r["id"]), 1),
                "freshness_basis": basis,
                "reasons": _reason_text(r, profile_tags),
            }
        )
    ranked.sort(key=lambda x: (x["score"], x["freshness_days"]), reverse=True)
    return ranked[:limit]


def _reason_text(row, profile_tags) -> str:
    bits = []
    if row["reward_max"]:
        bits.append(f"max ${row['reward_max']:,}")
    if row["hunter_count"] is not None:
        bits.append(f"{row['hunter_count']} hunters")
    if row["scope_shrinking"]:
        bits.append("scope shrinking")
    return "; ".join(bits) if bits else "no metadata"