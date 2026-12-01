"""Program ranking per A4.

score = 0.40 * freshness_composite + 0.25 * log10(reward_max+1)/6
      + 0.25 * fit(tag overlap with PROFILE) + 0.10 * low_competition

Changes:
  B10 fix : reward_max guarded against negatives so log10 never blows up.
  B17/I1  : _tags_for now reads the `tags` column from `programs`, making
             W_FIT = 0.25 live for all programs that have tag data.
  I3      : scope_shrinking programs receive a 0.5× score multiplier.
  I4      : freshness is a blend of decay-from-age (60%) and 14-day scope
             momentum (40%), rewarding recently-active programs.
"""

import math
from datetime import datetime, timezone

UTC = timezone.utc

from .db import connection

W_FRESH = 0.35
W_REWARD = 0.20
W_FIT = 0.20
W_COMP = 0.15
W_GROWTH = 0.10

from .events import eligibility  # noqa: E402

# I3: shrinking programs are penalised.
_SHRINK_MULTIPLIER = 0.5


def _freshness(days: float) -> float:
    """Higher for recent activity; decays over ~60 days."""
    return max(0.0, 1.0 - days / 60.0)


def _momentum(program_id: int) -> float:
    """I4: fraction of 'max momentum' represented by new scopes in last 14 days.

    5 new scopes in a 14-day window → momentum = 1.0.
    """
    with connection() as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM scope_changes sc "
            "JOIN scopes s ON s.id = sc.scope_id "
            "WHERE s.program_id = ? "
            "AND sc.change_type = 'new' "
            "AND sc.detected_at >= date('now', '-14 days')",
            (program_id,),
        ).fetchone()
    return min(1.0, (n["n"] if n else 0) / 5.0)


def _freshness_composite(program_id: int, days: float) -> float:
    """I4: blend age-decay with 14-day momentum."""
    return 0.6 * _freshness(days) + 0.4 * _momentum(program_id)


def _reward_log(reward_max: int) -> float:
    # B10 fix: guard against zero / negative values so log10 never raises.
    return math.log10(max(0, reward_max) + 1) / 6.0


def _fit(tags: list[str], profile_tags: list[str]) -> float:
    if not tags:
        return 0.0
    return min(1.0, sum(1 for t in tags if t in profile_tags) / 3.0)


def _competition(hunter_count: int | None) -> float:
    if hunter_count is None:
        return 0.3  # unknown competition: neutral
    return max(0.0, 1.0 - hunter_count / 500.0)


def _days_since_newest(program_id: int) -> float:
    with connection() as conn:
        row = conn.execute(
            "SELECT MAX(first_seen) AS newest FROM scopes WHERE program_id=?", (program_id,)
        ).fetchone()
        row2 = conn.execute(
            "SELECT added_at FROM programs WHERE id=?", (program_id,)
        ).fetchone()
    raw = None
    if row and row["newest"]:
        raw = row["newest"]
    elif row2 and row2["added_at"]:
        raw = row2["added_at"]
    if not raw:
        return 0.0
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return 0.0
    if dt.tzinfo is not None:
        # Normalise any aware timestamp to naive UTC so subtraction is safe.
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    now = datetime.now(UTC).replace(tzinfo=None)
    return max(0.0, (now - dt).total_seconds() / 86400.0)


def _days_since(raw: str) -> float:
    """Days since an upstream ISO date. Unknown dates count as old."""
    if not raw:
        return 999.0
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return 999.0
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    now = datetime.now(UTC).replace(tzinfo=None)
    return max(0.0, (now - dt).total_seconds() / 86400.0)


def _tags_for(program_id: int) -> list[str]:
    """I1 fix: read the `tags` TEXT column instead of returning a placeholder [].

    Tags are stored as a comma-separated string populated by sources.
    """
    with connection() as conn:
        row = conn.execute(
            "SELECT tags FROM programs WHERE id=?", (program_id,)
        ).fetchone()
    if row is None or not row["tags"]:
        return []
    return [t.strip() for t in row["tags"].split(",") if t.strip()]


def score_program(program_id: int, profile_tags: list[str]) -> float:
    with connection() as conn:
        row = conn.execute("SELECT * FROM programs WHERE id=?", (program_id,)).fetchone()
    if row is None:
        return 0.0
    ok, _reasons = eligibility(row)
    if not ok:
        # KYC, a fee to file or a geography block are hard gates for this
        # researcher, not soft score penalties.
        return 0.0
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
    keys = row.keys()
    if "verification" in keys and row["verification"] == "unverified":
        score *= 0.8
    if "launch_date" in keys and row["launch_date"]:
        launched = _days_since(row["launch_date"])
        if launched <= 7:
            score += 0.05
    score = round(min(1.0, max(0.0, score)), 3)
    if row["scope_shrinking"]:
        score = round(score * _SHRINK_MULTIPLIER, 3)
    return score


def top_targets(profile_tags: list[str], limit: int = 10) -> list[dict]:
    """Return the top `limit` programs by score with reason strings."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, name, reward_max, hunter_count, scope_shrinking "
            "FROM programs ORDER BY id"
        ).fetchall()
    ranked = []
    for r in rows:
        score = score_program(r["id"], profile_tags)
        ranked.append(
            {
                "id": r["id"],
                "name": r["name"],
                "reward_max": r["reward_max"],
                "hunter_count": r["hunter_count"],
                "scope_shrinking": bool(r["scope_shrinking"]),
                "score": score,
                "freshness_days": round(_days_since_newest(r["id"]), 1),
                "reasons": _reason_text(r, score, profile_tags),
            }
        )
    ranked.sort(key=lambda x: x["score"], reverse=True)
    return ranked[:limit]


def _reason_text(row, score, profile_tags) -> str:
    bits = []
    if row["reward_max"]:
        bits.append(f"max ${row['reward_max']:,}")
    if row["hunter_count"] is not None:
        bits.append(f"{row['hunter_count']} hunters")
    if row["scope_shrinking"]:
        bits.append("⚠ scope shrinking")
    return "; ".join(bits) if bits else "no metadata"