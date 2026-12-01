"""Change events and eligibility helpers shared by sources and the ranker."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from .db import connection, transaction


def normalise_title(text: str) -> str:
    """Make an external feed title safe to store and print."""
    text = re.sub(r"\s*\u2014\s*", ": ", text)
    text = re.sub(r"\s*\u2013\s*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _hash(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def record_snapshot(program_id: int, source: str, payload: dict) -> str | None:
    """Store a normalized snapshot and emit a change event when it moves.

    Returns the event type emitted, or None when nothing changed.
    """
    digest = _hash(payload)
    with connection() as conn:
        old = conn.execute(
            "SELECT content_hash FROM snapshots WHERE program_id=? AND source=?",
            (program_id, source),
        ).fetchone()
    if old and old["content_hash"] == digest:
        return None
    event = "SNAPSHOT_NEW" if old is None else "SNAPSHOT_CHANGED"
    with transaction() as conn:
        conn.execute(
            "INSERT INTO snapshots(program_id, source, content_hash, payload_json) "
            "VALUES(?,?,?,?) ON CONFLICT(program_id, source) DO UPDATE SET "
            "content_hash=excluded.content_hash, captured_at=datetime('now'), "
            "payload_json=excluded.payload_json",
            (program_id, source, digest, json.dumps(payload, sort_keys=True)),
        )
        conn.execute(
            "INSERT INTO change_feed(program_id, source, event_type, content_hash, detail) "
            "VALUES(?,?,?,?,?)",
            (program_id, source, event, digest, json.dumps(payload, sort_keys=True)[:500]),
        )
    return event


def record_event(program_id: int | None, source: str, event_type: str,
                 detail: str, confirmed: bool = False) -> int:
    """Emit one change event. Negative changes should be confirmed twice."""
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO change_feed(program_id, source, event_type, detail, confirmed_at) "
            "VALUES(?,?,?,?,?)",
            (program_id, source, event_type, detail,
             datetime.now(timezone.utc).isoformat() if confirmed else None),
        )
        return int(cur.lastrowid or 0)


NEGATIVE_EVENTS = {
    "SCOPE_REMOVED", "REWARD_DOWN", "STATUS_CLOSED", "PROGRAM_PAUSED",
}


def eligibility(row) -> tuple[bool, list[str]]:
    """Hard gates for this researcher: solo, Kenya, no KYC passed."""
    reasons: list[str] = []
    keys = row.keys()
    if "kyc_required" in keys and row["kyc_required"] == 1:
        reasons.append("KYC required")
    if "filing_fee" in keys and row["filing_fee"] == 1:
        reasons.append("fee to file")
    if "geo_restricted" in keys and row["geo_restricted"] == 1:
        reasons.append("geography restricted")
    if "safe_harbor" in keys and row["safe_harbor"] == 0:
        reasons.append("no safe harbor")
    return (not reasons, reasons)


def confirm_pending(event_type: str) -> int:
    """Mark unconfirmed negative events as confirmed once seen twice."""
    if event_type not in NEGATIVE_EVENTS:
        return 0
    with transaction() as conn:
        cur = conn.execute(
            "UPDATE change_feed SET confirmed_at=datetime('now') "
            "WHERE event_type=? AND confirmed_at IS NULL",
            (event_type,),
        )
        return cur.rowcount
