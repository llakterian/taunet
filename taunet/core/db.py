"""SQLite persistence for Taunet (single file taunet.db)."""

import json
import re
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from ..config import db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS programs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    platform TEXT,
    policy_url TEXT,
    reward_min INTEGER,
    reward_max INTEGER,
    scope_type TEXT,
    hunter_count INTEGER,
    tags TEXT,
    scope_shrinking INTEGER NOT NULL DEFAULT 0,
    digest_sent_at TEXT,
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    first_indexed_at TEXT,
    source TEXT,
    kyc_required INTEGER,
    filing_fee INTEGER,
    safe_harbor INTEGER,
    geo_restricted INTEGER,
    program_model TEXT,
    asset_types TEXT,
    chain TEXT,
    reward_currency TEXT,
    response_time_hours INTEGER,
    report_count INTEGER,
    verification TEXT NOT NULL DEFAULT 'verified',
    launch_date TEXT,
    reward_class TEXT NOT NULL DEFAULT 'UNKNOWN',
    payment_reachability TEXT NOT NULL DEFAULT 'UNKNOWN',
    payout_asset TEXT,
    vesting TEXT,
    response_sla TEXT,
    dispute_process INTEGER,
    terms_flag TEXT,
    max_payout_original TEXT,
    known_issues_url TEXT
);
CREATE TABLE IF NOT EXISTS policy_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    program_id INTEGER NOT NULL REFERENCES programs(id),
    url TEXT NOT NULL,
    body_hash TEXT NOT NULL,
    body TEXT,
    http_last_modified TEXT,
    jsonld_modified TEXT,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
    changed_terms TEXT
);
CREATE INDEX IF NOT EXISTS ux_policy_versions
    ON policy_versions(program_id, url, body_hash);
CREATE TABLE IF NOT EXISTS researcher_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL DEFAULT 'default',
    jurisdiction TEXT,
    timezone TEXT,
    languages TEXT,
    payment_rails TEXT,
    fit_tags TEXT,
    reachable_platforms TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS feed_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    feed TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT,
    guid TEXT,
    published TEXT,
    detected_at TEXT NOT NULL DEFAULT (datetime('now')),
    event_type TEXT NOT NULL DEFAULT 'new_program',
    program_id INTEGER REFERENCES programs(id),
    verification TEXT NOT NULL DEFAULT 'unverified',
    payload_json TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_feed_item ON feed_items(feed, guid);
CREATE TABLE IF NOT EXISTS change_feed (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    program_id INTEGER REFERENCES programs(id),
    source TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detected_at TEXT NOT NULL DEFAULT (datetime('now')),
    confirmed_at TEXT,
    content_hash TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS snapshots (
    program_id INTEGER NOT NULL REFERENCES programs(id),
    source TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    captured_at TEXT NOT NULL DEFAULT (datetime('now')),
    payload_json TEXT,
    PRIMARY KEY(program_id, source)
);
CREATE TABLE IF NOT EXISTS scopes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    program_id INTEGER NOT NULL REFERENCES programs(id),
    kind TEXT NOT NULL,          -- repo | domain | contract | wildcard
    value TEXT NOT NULL,
    first_seen TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_scopes_value ON scopes(program_id, kind, value);
CREATE TABLE IF NOT EXISTS scope_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_id INTEGER REFERENCES scopes(id),
    change_type TEXT NOT NULL,   -- new | removed | modified
    detected_at TEXT NOT NULL DEFAULT (datetime('now')),
    evidence_url TEXT,
    keyword_hits TEXT
);
CREATE TABLE IF NOT EXISTS policies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    program_id INTEGER NOT NULL REFERENCES programs(id),
    raw_text TEXT,
    known_issues_url TEXT,
    safe_harbor TEXT,
    parsed_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS secret_hits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT,
    path TEXT,
    rule TEXT,
    verified_bool INTEGER,
    status TEXT NOT NULL DEFAULT 'UNREVIEWED',
    found_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_secret_hit ON secret_hits(repo, path, rule);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    payload_json TEXT,
    channel TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    sent_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    module TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    status TEXT,
    new_items INTEGER DEFAULT 0,
    changed_items INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS security_news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    url TEXT,
    source TEXT,
    published TEXT,
    found_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or db_path())
    conn.row_factory = sqlite3.Row
    return conn


def init_db(path: str | None = None) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()


def _migrate(conn) -> None:
    """Idempotent schema migrations for existing databases.

    1. Move legacy news headlines out of `programs` into `security_news`.
    2. Add new columns to `programs` (tags, scope_shrinking, digest_sent_at)
       for instances created before these columns existed.
    3. Deduplicate secret_hits and add the unique index.
    """
    # --- legacy news migration ---
    rows = conn.execute(
        "SELECT id, name, policy_url FROM programs WHERE source='news'"
    ).fetchall()
    for r in rows:
        pid = r["id"]
        has_scope = conn.execute(
            "SELECT 1 FROM scopes WHERE program_id=? LIMIT 1", (pid,)
        ).fetchone()
        if has_scope:
            conn.execute(
                "UPDATE programs SET source='incident', scope_type='incident' WHERE id=?",
                (pid,),
            )
            continue
        conn.execute(
            "INSERT INTO security_news(title, url, source, found_at) "
            "SELECT ?, ?, 'legacy-news', datetime('now') "
            "WHERE NOT EXISTS (SELECT 1 FROM security_news WHERE title=?)",
            (r["name"][:200], r["policy_url"] or None, r["name"][:200]),
        )
        conn.execute("DELETE FROM programs WHERE id=?", (pid,))
    if rows:
        conn.execute("DELETE FROM scope_changes WHERE scope_id IS NULL")
    conn.execute(
        "UPDATE alerts SET type='SECURITY_NEWS' "
        "WHERE type='POST_INCIDENT_LIKELY_PROGRAM'"
    )

    # --- add new programs columns (safe on existing DBs) ---
    _add_column(conn, "programs", "tags", "TEXT")
    _add_column(conn, "programs", "scope_shrinking", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "programs", "digest_sent_at", "TEXT")
    # Phase 1 eligibility and freshness fields. NULL means unknown, which is
    # treated as neutral by the scorer; only explicit 1 gates a program out.
    for col in ("kyc_required", "filing_fee", "safe_harbor", "geo_restricted",
                "response_time_hours", "report_count"):
        _add_column(conn, "programs", col, "INTEGER")
    for col in ("program_model", "asset_types", "chain", "reward_currency",
                "launch_date"):
        _add_column(conn, "programs", col, "TEXT")
    _add_column(conn, "programs", "verification", "TEXT NOT NULL DEFAULT 'verified'")
    # ALTER TABLE requires a constant default, so legacy alerts get the epoch
    # and age out of the digest window. Fresh databases use datetime('now')
    # from SCHEMA.
    _add_column(conn, "alerts", "created_at", "TEXT NOT NULL DEFAULT '1970-01-01'")
    # Phase 2 columns: program class, reachability and payment terms.
    _add_column(conn, "programs", "reward_class",
                "TEXT NOT NULL DEFAULT 'UNKNOWN'")
    _add_column(conn, "programs", "payment_reachability",
                "TEXT NOT NULL DEFAULT 'UNKNOWN'")
    for col in ("payout_asset", "vesting", "response_sla", "terms_flag",
                "max_payout_original"):
        _add_column(conn, "programs", col, "TEXT")
    _add_column(conn, "programs", "dispute_process", "INTEGER")
    _add_column(conn, "programs", "first_indexed_at", "TEXT")
    _add_column(conn, "programs", "known_issues_url", "TEXT")
    # Two timestamps, both stored. first_indexed_at is when Taunet first saw
    # the program; for old rows the earliest feed sighting is the best record,
    # and added_at is the fallback.
    conn.execute(
        "UPDATE programs SET first_indexed_at=(SELECT MIN(f.detected_at) FROM "
        "feed_items f WHERE f.program_id=programs.id) "
        "WHERE first_indexed_at IS NULL"
    )
    conn.execute(
        "UPDATE programs SET first_indexed_at=added_at WHERE first_indexed_at IS NULL"
    )
    # Backfill repair: rows where we recorded the upstream date as our own
    # first sight must say when we actually saw them. The earliest feed item
    # above is the witness; where there is none, keep the row as it is.
    conn.execute(
        "UPDATE programs SET launch_date=first_indexed_at "
        "WHERE launch_date IS NOT NULL AND launch_date=added_at "
        "AND first_indexed_at IS NOT NULL AND first_indexed_at <> added_at"
    )

    # Repair rows written before Unicode was stored as real characters. A
    # literal backslash-u sequence in a TEXT column means the old writer used
    # ensure_ascii=True. Decoding it is idempotent and lossless for valid
    # sequences; anything without a full four hex digits is left alone.
    conn.create_function("taunet_unfix", 1, unescape_text, deterministic=True)
    for table, column in (("change_feed", "detail"),
                          ("snapshots", "payload_json"),
                          ("feed_items", "payload_json")):
        try:
            conn.execute(
                f"UPDATE {table} SET {column}=taunet_unfix({column}) "
                f"WHERE instr({column}, char(92)||'u')>0"
            )
        except sqlite3.OperationalError:
            pass  # table or column predates this build

    # Rewrite first sight rows that still carry a raw JSON blob as their detail.
    from .events import first_seen_summary  # local import, no module cycle

    try:
        legacy = conn.execute(
            "SELECT cf.id AS id, cf.detail AS detail, cf.content_hash AS content_hash FROM change_feed cf "
            "WHERE event_type='SNAPSHOT_NEW' AND detail LIKE '{%'"
        ).fetchall()
        for row in legacy:
            payload = None
            try:
                parsed = json.loads(row["detail"])
                payload = parsed if isinstance(parsed, dict) else None
            except (json.JSONDecodeError, TypeError):
                # The detail was truncated at 500 characters, so rebuild it from
                # the stored snapshot that carried the same hash.
                snap = conn.execute(
                    "SELECT payload_json FROM snapshots WHERE content_hash=?",
                    (row["content_hash"],),
                ).fetchone() if row["content_hash"] else None
                if snap:
                    try:
                        snap_json = json.loads(snap["payload_json"])
                        payload = snap_json if isinstance(snap_json, dict) else None
                    except (json.JSONDecodeError, TypeError):
                        payload = None
            if payload:
                conn.execute(
                    "UPDATE change_feed SET detail=? WHERE id=?",
                    (first_seen_summary(payload)[:500], row["id"]),
                )
    except sqlite3.OperationalError:
        pass

    # --- deduplicate secret_hits and add unique index ---
    # Drop duplicate rows, keeping the earliest (lowest id) per (repo, path, rule).
    conn.execute(
        "DELETE FROM secret_hits WHERE id NOT IN ("
        "  SELECT MIN(id) FROM secret_hits GROUP BY repo, path, rule"
        ")"
    )
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_secret_hit "
            "ON secret_hits(repo, path, rule)"
        )
    except sqlite3.OperationalError:
        pass  # index already exists


def _add_column(conn, table: str, column: str, definition: str) -> None:
    """Add a column to `table` if it doesn't already exist."""
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    except sqlite3.OperationalError:
        pass  # column already present


_ESC_RE = re.compile(r"\\u([0-9a-fA-F]{4})")


def unescape_text(value: Any) -> Any:
    """Turn a stored backslash-u escape sequence back into real characters.

    The first sweep wrote JSON with ensure_ascii=True, so Cyrillic and Arabic
    vendor names arrived as the six characters \\u041f. Idempotent: running it
    on already decoded text changes nothing.
    """
    if not value or not isinstance(value, str) or "\\u" not in value:
        return value

    def repl(m: "re.Match") -> str:
        try:
            return chr(int(m.group(1), 16))
        except (ValueError, OverflowError):
            return m.group(0)

    return _ESC_RE.sub(repl, value)


@contextmanager
def transaction(path: str | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


#: state (cursors per module):
def get_state(key: str, default: str | None = None) -> str | None:
    with connection() as conn:
        row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(key: str, value: str) -> None:
    with transaction() as conn:
        conn.execute(
            "INSERT INTO state(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def payload(row: sqlite3.Row) -> dict[str, Any]:
    """JSON-encode a row for alert payloads."""
    return {k: row[k] for k in row.keys()}


def record_alert(type_: str, payload_json: dict | None = None, channel: str | None = None) -> None:
    with transaction() as conn:
        conn.execute(
            "INSERT INTO alerts(type,payload_json,channel) VALUES(?,?,?)",
            (type_, json.dumps(payload_json) if payload_json else None, channel))