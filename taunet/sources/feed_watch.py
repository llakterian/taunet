"""Source: feed_watch: public RSS feeds for new programs and scope movement.

This is the fast early-warning layer. Four public feeds are polled on a short
interval:

  bountyindex.in/feed.xml        newly discovered programs
  bountyindex.in/whats-new.xml   scope, reward and policy movement
  bountyhunte.rs/programs/feed.xml   new programs across 10 platforms
  bountyhunte.rs/changes/feed.xml    launches, reward bumps, scope flips

Every item lands in `feed_items` with its upstream timestamp and a verification
state. New programs become `programs` rows with `launch_date` set from pubDate,
so freshness is based on when the program actually launched rather than when we
happened to see it. Nothing here is a primary source: rows are marked
'unverified' until a primary platform page is checked.

PASSIVE: reads four public RSS files. Never probes a target.
"""

from __future__ import annotations

import logging
import re
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from ..core import get_state, set_state, transaction
from ..core.classify import reward_class
from ..core.events import normalise_title, record_event
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.feed_watch")

FEEDS = [
    ("bountyindex-new", "bountyindex", "https://bountyindex.in/feed.xml", "new_program"),
    ("bountyindex-changes", "bountyindex", "https://bountyindex.in/whats-new.xml", "change"),
    ("bountyhunte-new", "bountyhunte.rs", "https://bountyhunte.rs/programs/feed.xml", "new_program"),
    ("bountyhunte-changes", "bountyhunte.rs", "https://bountyhunte.rs/changes/feed.xml", "change"),
]
POLL_MINUTES = 15
MAX_ITEMS = 100


def parse_feed(body: str) -> list[dict]:
    """Parse an RSS 2.0 feed into flat items. Empty body is a degradation."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise SourceDegraded(f"feed_watch: malformed RSS ({exc})") from exc
    items = []
    for node in root.findall("./channel/item"):
        def txt(tag: str) -> str:
            el = node.find(tag)
            return (el.text or "").strip() if el is not None else ""

        raw_pub = txt("pubDate")
        published = None
        if raw_pub:
            try:
                dt = parsedate_to_datetime(raw_pub)
                published = dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
            except (TypeError, ValueError):
                published = None
        items.append(
            {
                "title": normalise_title(txt("title")),
                "url": txt("link") or None,
                "guid": txt("guid") or txt("link") or None,
                "published": published,
                "description": normalise_title(txt("description")),
            }
        )
    return items


def _platform(item: dict) -> str | None:
    known = ["hackerone", "bugcrowd", "intigriti", "yeswehack", "immunefi",
             "hackenproof", "cantina", "huntr", "sherlock", "code4rena",
             "codehawks", "standoff", "auditone"]
    blob = (item["title"] + " " + item["description"]).lower()
    for name in known:
        if name in blob:
            return name
    return None


def _event_type(feed_key: str, item: dict) -> str:
    if feed_key.endswith("-new"):
        return "NEW_PROGRAM"
    title = item["title"].lower()
    if "scope" in title and "remov" in item["description"].lower():
        return "SCOPE_REMOVED"
    if "scope" in title:
        return "SCOPE_CHANGED"
    if "reward" in title:
        return "REWARD_CHANGED"
    if "status" in title or "clos" in title:
        return "STATUS_CHANGED"
    return "PROGRAM_CHANGED"


def canonical_name(title: str) -> str:
    """Strip an aggregator's platform suffix so two feeds name one program."""
    name = normalise_title(title)
    name = re.sub(
        r":\s*(?:cantina|immunefi|hackerone|bugcrowd|intigriti|yeswehack|"
        r"hackenproof|huntr|sherlock|code4rena|codehawks|standoff|auditone)"
        r"\s*\([^)]*\)\s*$",
        "", name, flags=re.IGNORECASE,
    )
    name = re.sub(r"\s*\((?:web3 )?bounty\)\s*$", "", name, flags=re.IGNORECASE)
    return name.strip()


def _program_id(conn, name: str) -> int | None:
    target = canonical_name(name).lower()
    for row in conn.execute("SELECT id, name FROM programs").fetchall():
        if canonical_name(row["name"]).lower() == target:
            return int(row["id"])
    return None


def source_run(cfg):
    last = get_state("feed_watch:last_success")
    if last:
        try:
            last_dt = datetime.fromisoformat(last)
            if datetime.now(timezone.utc) - last_dt < timedelta(minutes=POLL_MINUTES):
                return {"new": 0, "changed": 0, "note": "cached"}
        except ValueError:
            pass

    client = RetryingRateLimited(requests_per_min=8)
    new_items = 0
    changed = 0
    failed = 0
    for feed_key, source_name, url, _kind in FEEDS:
        try:
            _, body = client.get_text(url)
        except (urllib.error.URLError, OSError) as exc:
            log.warning("feed_watch: %s unreachable: %s", feed_key, exc)
            failed += 1
            continue
        try:
            items = parse_feed(body)[:MAX_ITEMS]
        except SourceDegraded as exc:
            log.warning("feed_watch: %s degraded: %s", feed_key, exc)
            failed += 1
            continue
        if not items:
            failed += 1
            continue

        for item in items:
            guid = item["guid"] or item["title"][:200]
            event_type = _event_type(feed_key, item)
            with transaction() as conn:
                seen = conn.execute(
                    "SELECT id FROM feed_items WHERE feed=? AND guid=?",
                    (feed_key, guid[:500]),
                ).fetchone()
                if seen:
                    continue
                pid = _program_id(conn, item["title"])
                if event_type == "NEW_PROGRAM" and pid is None:
                    cur = conn.execute(
                        "INSERT INTO programs(name, platform, policy_url, scope_type, "
                        "tags, source, verification, launch_date, added_at, "
                        "first_indexed_at, program_model, reward_class) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (canonical_name(item["title"])[:200], _platform(item), item["url"], "multi",
                         None, source_name, "unverified", item["published"],
                         datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
                         datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
                         "vdp" if "vdp" in item["description"].lower() else "bounty",
                         reward_class(None, "unverified")),
                    )
                    pid = int(cur.lastrowid)
                    new_items += 1
                conn.execute(
                    "INSERT INTO feed_items(feed, source, title, url, guid, published, "
                    "event_type, program_id, verification, payload_json) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (feed_key, source_name, item["title"], item["url"], guid[:500],
                     item["published"], event_type, pid, "unverified",
                     item["description"] or None),
                )
            if pid is not None:
                record_event(pid, source_name, event_type,
                             f"{item['title']} ({feed_key})")
                changed += 1

    if failed == len(FEEDS):
        raise SourceDegraded("feed_watch: all public feeds unreachable or empty")
    set_state("feed_watch:last_success", datetime.now(timezone.utc).isoformat())
    return {"new": new_items, "changed": changed}


@source("feed_watch", help="Public RSS early warning for new programs and change events")
def feed_watch(cfg):
    return source_run(cfg)


__all__ = ["feed_watch", "parse_feed", "FEEDS"]
