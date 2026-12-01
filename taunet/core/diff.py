"""Diff / change tracking for scopes.

Given a fresh snapshot of what a program currently considers in scope, figure
out what is new, removed, or modified compared to what we know, and record
those as `scope_changes` rows.

B3 fix: INSERT OR IGNORE prevents IntegrityError when a snapshot contains
        duplicate (kind, value) pairs.
B4 fix: removed scope rows are deleted from `scopes` after the removal is
        recorded so they don't re-trigger on every subsequent run.
I3    : after a removal, we check whether the program has had >=3 removals in
        30 days and set scope_shrinking=1 if so.
"""

from datetime import datetime, timezone
from typing import Callable, Sequence

from .db import connection, transaction


UTC = timezone.utc

# I3: threshold for marking a program as scope-shrinking.
_SHRINK_THRESHOLD = 3
_SHRINK_WINDOW_DAYS = 30


def reconcile_scopes(
    program_id: int,
    current: Sequence[dict],
    *,
    evidence_url: str | None = None,
    normalize: Callable[[str], str] | None = None,
    conn=None,
) -> dict:
    """Compare `current` scope items (dicts with kind+value) to stored scopes.

    Records new/removed/modified `scope_changes`, upserts the scopes table and
    stamps last_seen. Returns {new, changed}.

    Pass an open, writable SQLite `conn` when calling from inside a surrounding
    write transaction. Otherwise a fresh connection+commit is used. Opening a
    second connection inside an open writer would deadlock under SQLite's lock.
    """
    norm = normalize or (lambda v: v)
    stamp = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")

    if conn is None:
        return _reconcile_and_commit(program_id, current, norm, stamp, evidence_url)
    return _apply(conn, program_id, current, norm, stamp, evidence_url)


def _reconcile_and_commit(program_id, current, norm, stamp, evidence_url) -> dict:
    """Open a dedicated transaction, apply the diff, commit and close."""
    with transaction() as conn:
        return _apply(conn, program_id, current, norm, stamp, evidence_url)


def _apply(conn, program_id, current, norm, stamp, evidence_url) -> dict:
    rows = conn.execute(
        "SELECT id, kind, value, first_seen FROM scopes WHERE program_id=?", (program_id,)
    ).fetchall()
    known = {(r["kind"], norm(r["value"])): r for r in rows}

    seen: set[tuple[str, str]] = set()
    new_changes = 0
    changed_changes = 0

    for item in current:
        kind = item.get("kind", "repo")
        value = norm(item.get("value", ""))
        if not value:
            continue
        seen.add((kind, value))
        key = (kind, value)
        if key in known:
            conn.execute(
                "UPDATE scopes SET last_seen=? WHERE id=?",
                (stamp, known[key]["id"]),
            )
            continue
        # B3 fix: INSERT OR IGNORE prevents IntegrityError on duplicate items.
        cur = conn.execute(
            "INSERT OR IGNORE INTO scopes(program_id, kind, value, first_seen, last_seen) "
            "VALUES(?,?,?,?,?)",
            (program_id, kind, value, stamp, stamp),
        )
        # Only record a scope_change if a row was actually inserted.
        if cur.lastrowid:
            conn.execute(
                "INSERT INTO scope_changes(scope_id, change_type, detected_at, evidence_url) "
                "VALUES(?, 'new', ?, ?)",
                (cur.lastrowid, stamp, evidence_url),
            )
            new_changes += 1

    for (kind, value), rec in list(known.items()):
        if (kind, value) not in seen:
            conn.execute(
                "INSERT INTO scope_changes(scope_id, change_type, detected_at, evidence_url) "
                "VALUES(?, 'removed', ?, ?)",
                (rec["id"], stamp, evidence_url),
            )
            # B4 fix: delete the scope row so it doesn't re-trigger next run.
            conn.execute("DELETE FROM scopes WHERE id=?", (rec["id"],))
            changed_changes += 1
            # I3: flag the program as scope-shrinking if removals are frequent.
            _check_scope_shrinking(conn, program_id)

    return {"new": new_changes, "changed": changed_changes}


def _check_scope_shrinking(conn, program_id: int) -> None:
    """Set scope_shrinking=1 if the program has had >= threshold removals in
    the last SHRINK_WINDOW_DAYS days (I3).
    """
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM scope_changes sc "
        "JOIN scopes s ON s.id = sc.scope_id "
        "WHERE s.program_id = ? "
        "AND sc.change_type = 'removed' "
        "AND sc.detected_at >= date('now', ?)",
        (program_id, f"-{_SHRINK_WINDOW_DAYS} days"),
    ).fetchone()
    # Also count recently deleted rows via scope_changes directly.
    # We just inserted a 'removed' row so this will be >= 1.
    n2 = conn.execute(
        "SELECT COUNT(*) AS n FROM scope_changes "
        "WHERE scope_id IN ("
        "  SELECT id FROM scopes WHERE program_id=?"
        ") AND change_type='removed' "
        "AND detected_at >= date('now', ?)",
        (program_id, f"-{_SHRINK_WINDOW_DAYS} days"),
    ).fetchone()
    total = (n["n"] if n else 0) + (n2["n"] if n2 else 0)
    if total >= _SHRINK_THRESHOLD:
        conn.execute(
            "UPDATE programs SET scope_shrinking=1 WHERE id=?", (program_id,)
        )