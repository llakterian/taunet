"""Source: policy_archive: policy page versions and clause change alerts.

The precedent this reproduces: a payout dispute turned on a policy page whose
dateModified read 2026-11-20T10:30:05.187Z while the report had been submitted
on 17 November, and the clause applied only to reports submitted on or after
publication. Taunet should hold that timestamp for every program, forever,
without anyone thinking to ask.

Everything is a passive GET through the shared rate limited client, with the
same single redirect limit as every other source. Only a small batch of
programs is archived per run so the polling window never blows out.
"""

from __future__ import annotations

import hashlib
import logging
import re
import urllib.error

from ..core.db import connection, transaction
from ..core.events import clause_hits, visible_text
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("bountyradar.policy_archive")

MAX_BODY = 400 * 1024
MAX_PER_RUN = 6

LAST_MOD_RE = re.compile(
    r"dateModified[^0-9]{0,40}([0-9]{4}-[0-9]{2}-[0-9]{2}[^\"'<\s]{0,32})",
    re.IGNORECASE,
)
PUBLISHED_RE = re.compile(
    r"datePublished[^0-9]{0,40}([0-9]{4}-[0-9]{2}-[0-9]{2}[^\"'<\s]{0,32})",
    re.IGNORECASE,
)
def fetch_policy(url: str) -> dict | None:
    """GET a policy page and read its machine readable modification time."""
    client = RetryingRateLimited(requests_per_min=6)
    try:
        final_url, body = client.get_text(url, headers={
            "Accept": "text/html,application/xhtml+xml",
        })
    except (urllib.error.URLError, OSError, RuntimeError):
        return None
    if not body or len(body) < 40:
        return None
    head = body[:8000]
    return {
        "url": final_url or url,
        "body": body[:MAX_BODY],
        "jsonld_modified": _date_from(head, LAST_MOD_RE) or _date_from(head, PUBLISHED_RE),
    }


def _date_from(text: str, pattern: re.Pattern) -> str | None:
    m = pattern.search(text)
    return m.group(1).strip() if m else None


def store_version(program_id: int, url: str, page: dict) -> dict:
    """Store a policy version and report what changed."""
    body = page["body"] or ""
    digest = _hash(body)
    with transaction() as conn:
        latest = conn.execute(
            "SELECT body FROM policy_versions WHERE program_id=? AND url=? "
            "ORDER BY id DESC LIMIT 1",
            (program_id, url),
        ).fetchone()
        if latest and _hash(latest["body"] or "") == digest:
            return {"stored": False, "changed": False, "changed_terms": None}
        changed_terms = None
        if latest and latest["body"]:
            new_terms = clause_hits(visible_text(latest["body"]), visible_text(body))
            changed_terms = ", ".join(new_terms) or None
        conn.execute(
            "INSERT INTO policy_versions(program_id, url, body_hash, body, "
            "jsonld_modified, changed_terms) VALUES(?,?,?,?,?,?)",
            (program_id, url, digest, body, page["jsonld_modified"], changed_terms),
        )
        if changed_terms:
            log.info("policy clause change for program %s: %s",
                     program_id, changed_terms)
        return {"stored": True, "changed": True, "changed_terms": changed_terms}


def _hash(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8", "replace")).hexdigest()


def archive_targets(limit: int = MAX_PER_RUN) -> list[dict]:
    """Programs with a policy URL, never archived first, oldest archive first."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT p.id, p.name, p.policy_url, "
            "       (SELECT MAX(fetched_at) FROM policy_versions v "
            "        WHERE v.program_id=p.id) AS last_fetch "
            "FROM programs p WHERE p.policy_url LIKE 'http%' "
            "ORDER BY last_fetch IS NULL DESC, last_fetch ASC, p.id ASC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


@source("policy_archive",
        help="Store policy page versions and alert on exclusion clause changes")
def policy_archive(cfg):
    stored = changed = skipped = 0
    clauses: list[str] = []
    batch = archive_targets(MAX_PER_RUN)
    for row in batch:
        page = fetch_policy(row["policy_url"])
        if not page:
            skipped += 1
            continue
        result = store_version(row["id"], page["url"], page)
        if result["stored"]:
            stored += 1
        if result["changed_terms"]:
            changed += 1
            clauses.append(f"{row['name']}: {result['changed_terms']}")
    if not stored and skipped >= len(batch):
        raise SourceDegraded("policy_archive: no policy page could be read")
    return {"new": stored, "changed": changed, "clauses": clauses}


__all__ = ["policy_archive", "fetch_policy", "store_version", "visible_text",
           "archive_targets"]