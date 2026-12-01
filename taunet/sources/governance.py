"""Source: governance, monitor governance forums (Discourse) + proposal RSS.

For each Discourse base we run a search for "bug bounty" and extract proposal
title/link/date. Adding a "bug bounty" governance signal is itself
interesting (PROGRAM_LIKELY_INCOMING). Public RSS proposal trackers are also
polled.
"""

import json
import logging
import re
import urllib.error
import urllib.parse
from datetime import datetime

import xml.etree.ElementTree as ET

from ..core import transaction
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.governance")

BOUNTY_WORDS = re.compile(r"\bbug ?bounty\b|bounty program|bugbounty", re.IGNORECASE)


def discourse_search(base: str, client: RetryingRateLimited) -> list[dict]:
    """Search a Discourse forum for 'bug bounty' posts."""
    url = f"{base}/search.json?q={urllib.parse.quote('bug bounty')}"
    _, body = client.get_text(url)
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise SourceDegraded(f"governance: {base}/search.json not JSON") from exc
    topics = data.get("topics", data.get("posts", []))
    out = []
    for t in topics:
        out.append(
            {
                "title": t.get("title") or t.get("blurb") or "",
                "link": t.get("slug") and f"{base}/t/{t.get('slug')}" or "",
                "date": _to_iso(t.get("created_at") or t.get("last_posted_at")),
            }
        )
    return out


def parse_rss(body: str) -> list[dict]:
    """Parse an RSS/Atom feed into (title, link, date)."""
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
    }
    out = []
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise SourceDegraded(f"governance: RSS/Atom refusd to parse: {exc}") from exc

    for item in root.iter():
        tag = item.tag.rsplit("}", 1)[-1]  # strip any namespace
        if tag in ("item", "entry"):
            title = _child_text(item, "title")
            link = _child_text(item, "link")
            date = _child_text(item, "pubDate") or _child_text(item, "updated") or _child_text(item, "published")
            out.append({"title": title, "link": link, "date": _to_iso(date)})
    return out


def _child_text(item, tag: str) -> str:
    for child in item:
        name = child.tag.rsplit("}", 1)[-1]
        if name == tag:
            if tag == "link" and child.attrib.get("href"):
                return child.attrib["href"]
            return (child.text or "").strip()
    return ""


def _to_iso(value: str | None) -> str | None:
    if not value:
        return None
    # Accept ISO-ish or RSS-ish dates; best effort.
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d", "%a, %d %b %Y %H:%M:%S %z"):
        try:
            return datetime.strptime(value, fmt).isoformat()
        except ValueError:
            continue
    return value


def source_run(cfg):
    client = RetryingRateLimited(requests_per_min=10)
    signals = []
    for base in cfg.governance_forums:
        base = base.rstrip("/")
        try:
            signals.extend(discourse_search(base, client))
        except (SourceDegraded, urllib.error.URLError):
            log.warning("discourse search failed for %s", base)
    for feed_url in cfg.governance_rss:
        try:
            _, body = client.get_text(feed_url)
            signals.extend(parse_rss(body))
        except (SourceDegraded, urllib.error.URLError):
            log.warning("governance RSS failed for %s", feed_url)

    new = 0
    with transaction() as conn:
        for sig in signals:
            title = sig.get("title") or ""
            link = sig.get("link") or ""
            if not title:
                continue
            # B19 fix: apply the BOUNTY_WORDS filter that was defined but unused.
            if not BOUNTY_WORDS.search(title):
                log.debug("governance: skipping non-bounty signal: %.60s", title)
                continue
            # B8 fix: align truncation length: dedup lookup must use the same
            # slice as the INSERT so titles between 121-200 chars don't re-insert.
            title_stored = title[:200]
            exists = conn.execute(
                "SELECT id FROM programs WHERE name=? AND source='governance'", (title_stored,)
            ).fetchone()
            if exists:
                continue
            conn.execute(
                "INSERT INTO programs(name, platform, policy_url, scope_type, hunter_count, "
                "source) VALUES(?,?,?,?,?,?)",
                (title_stored, "governance", link, "proposal", None, "governance"))
            new += 1
    return {"new": new, "changed": 0}



@source("governance", help="Monitor governance forums and proposal RSS for bounty proposals")
def governance(cfg):
    return source_run(cfg)


__all__ = ["governance", "discourse_search", "parse_rss", "BOUNTY_WORDS"]