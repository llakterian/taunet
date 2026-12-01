"""Source: news: RSS watch for security incident reading feeds.

Keyword filter: breach|exploit|hack|raises|Series A|Series B + security hire.
Headlines are stored in the `security_news` table (a reading thread) and are
NOT bug-bounty target candidates; they do not enter `programs`.
"""

import logging
import re
import urllib.error
import xml.etree.ElementTree as ET

from ..core import transaction
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.news")

FEEDS = {
    "therecord": "https://therecord.media/feed",
    "bleepingcomputer": "https://www.bleepingcomputer.com/feed/",
    "securityweek": "https://www.securityweek.com/feed/",
}

INCIDENT_RE = re.compile(
    r"breach|exploit|hack|raises|series [ab]|security (director|lead|head|engineer)|cryptocurrency|liquidity"
    r"|oracle|exploit[d]?", re.IGNORECASE
)


def parse_match(body: str) -> list[dict]:
    """Parse RSS body, keep only items matching incident/funding keywords."""
    out = []
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise SourceDegraded(f"news: malformed RSS ({exc})") from exc
    for item in root.iter():
        tag = item.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        title = _child_text(item, "title")
        link = _child_text(item, "link")
        desc = _child_text(item, "description")
        date = (_child_text(item, "pubDate") or _child_text(item, "published")
                or _child_text(item, "updated"))
        haystack = f"{title} {desc}"
        if INCIDENT_RE.search(haystack):
            out.append({"title": title, "link": link, "date": date})
    return out


def _child_text(item, tag: str) -> str:
    for child in item:
        name = child.tag.rsplit("}", 1)[-1]
        if name == tag:
            if tag == "link" and child.attrib.get("href"):
                return child.attrib["href"]
            return (child.text or "").strip()
    return ""


def source_run(cfg):
    client = RetryingRateLimited(requests_per_min=5)
    new = 0
    with transaction() as conn:
        for name, url in FEEDS.items():
            try:
                _, body = client.get_text(url)
                items = parse_match(body)
            except (SourceDegraded, urllib.error.URLError) as exc:
                log.warning("news: %s failed (%s)", name, exc)
                continue
            for it in items:
                title = (it.get("title") or "")[:200]
                if not title:
                    continue
                exists = conn.execute(
                    "SELECT id FROM security_news WHERE title=? AND url=?",
                    (title, it.get("link")),
                ).fetchone()
                if exists:
                    continue
                conn.execute(
                    "INSERT INTO security_news(title, url, source, published) "
                    "VALUES(?,?,?,?)",
                    (title, it.get("link"), name, it.get("date")),
                )
                new += 1
    return {"new": new, "changed": 0}


@source("news", help="RSS watch for incidents/funding a likely program follows")
def news(cfg):
    return source_run(cfg)


__all__ = ["news", "parse_match", "INCIDENT_RE"]