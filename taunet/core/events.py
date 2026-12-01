"""Change events, eligibility and human readable diffs."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from .db import connection, transaction

#: Keys whose change is worth a line in a digest. Order is the display order.
DIFF_KEYS = (
    ("max_bounty", "top reward"),
    ("min_bounty", "lowest reward"),
    ("kyc", "KYC required"),
    ("name", "name"),
    ("status", "status"),
    ("launchDate", "launch date"),
    ("assetTypes", "asset types"),
    ("projectTypes", "project types"),
    ("stage1Hash", "scope hash"),
    ("url", "policy link"),
)


def dumps(payload) -> str:
    """JSON text that keeps Cyrillic, Arabic and CJK readable."""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)


def normalise_title(text: str) -> str:
    """Make an external feed title safe to store and print."""
    text = re.sub(r"\s*\u2014\s*", ": ", text)
    text = re.sub(r"\s*\u2013\s*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
SCRIPT_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
TAG_RE = re.compile(r"<[^>]+>")


def visible_text(body: str) -> str:
    """Strip tags, scripts and comments so clause matching reads prose only."""
    text = HTML_COMMENT_RE.sub(" ", body or "")
    text = SCRIPT_RE.sub(" ", text)
    text = TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _hash(payload: dict) -> str:
    return hashlib.sha256(dumps(payload).encode("utf-8")).hexdigest()


def first_seen_summary(payload: dict) -> str:
    """One readable line for the first snapshot of a program."""
    bits = []
    if payload.get("max_bounty"):
        bits.append(f"top reward {_short(payload['max_bounty'])}")
    if payload.get("maxBountyRub"):
        bits.append(f"top reward {_short(payload['maxBountyRub'])} RUB")
    if payload.get("kyc") is not None:
        bits.append(f"KYC required {_short(payload['kyc'])}")
    if payload.get("assetTypes"):
        bits.append("assets " + _short(payload["assetTypes"]))
    if payload.get("vendor"):
        bits.append("vendor " + _short(payload["vendor"]))
    if payload.get("launchDate"):
        bits.append("launched " + _short(payload["launchDate"]))
    return "first snapshot: " + (", ".join(bits) or "no fields")


def record_snapshot(program_id: int, source: str, payload: dict) -> str | None:
    """Store a normalized snapshot and emit a change event when it moves.

    Returns the event type, or None when nothing changed.
    """
    digest = _hash(payload)
    with connection() as conn:
        old = conn.execute(
            "SELECT content_hash, payload_json FROM snapshots "
            "WHERE program_id=? AND source=?",
            (program_id, source),
        ).fetchone()
    if old and old["content_hash"] == digest:
        return None
    event = "SNAPSHOT_NEW" if old is None else "SNAPSHOT_CHANGED"
    if old is None:
        detail = first_seen_summary(payload)
    else:
        detail = ""
        if old["payload_json"]:
            try:
                before = json.loads(old["payload_json"])
            except (json.JSONDecodeError, TypeError):
                before = None
            if isinstance(before, dict):
                detail = diff_summary(before, payload)
    with transaction() as conn:
        conn.execute(
            "INSERT INTO snapshots(program_id, source, content_hash, payload_json) "
            "VALUES(?,?,?,?) ON CONFLICT(program_id, source) DO UPDATE SET "
            "content_hash=excluded.content_hash, captured_at=datetime('now'), "
            "payload_json=excluded.payload_json",
            (program_id, source, digest, dumps(payload)),
        )
        conn.execute(
            "INSERT INTO change_feed(program_id, source, event_type, content_hash, detail) "
            "VALUES(?,?,?,?,?)",
            (program_id, source, event, digest, detail[:500]),
        )
    return event


def diff_summary(before: dict, after: dict) -> str:
    """Human readable field by field diff: 'field: old -> new'."""
    lines = []
    for key, label in DIFF_KEYS:
        if key not in before and key not in after:
            continue
        old = _short(before.get(key))
        new = _short(after.get(key))
        if old != new:
            lines.append(f"{label}: {old} to {new}")
    return "; ".join(lines) if lines else "content changed"


def _short(value) -> str:
    if value is None or value == "":
        return "empty"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (dict, list)):
        value = dumps(value)
    text = str(value)
    return text if len(text) <= 60 else text[:57] + "..."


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


#: Clause words whose change alters what a researcher is owed.
CLAUSE_TERMS = (
    "previously known", "duplicate", "out of scope", "eligibility",
    "kyc", "vesting", "previously-reported",
)

CLAUSE_RE = re.compile(
    "|".join(re.escape(t) for t in CLAUSE_TERMS), re.IGNORECASE
)


def clause_hits(before: str, after: str) -> list[str]:
    """Terms present in the new text but not in the old text."""
    old_terms = {m.group(0).lower() for m in CLAUSE_RE.finditer(before or "")}
    new_terms = {m.group(0).lower() for m in CLAUSE_RE.finditer(after or "")}
    return sorted(new_terms - old_terms)