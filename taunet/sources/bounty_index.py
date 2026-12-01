"""Source: bounty_index: ProjectDiscovery public-bug-bounty-programs inventory.

Fetches the community-curated, machine-readable JSON of active bug-bounty and
responsible-disclosure programs. Only programs actually paying a bounty
(`bounty: true`) become huntable targets in `programs`; their domains are also
recorded as in-scope `domains` so they surface as fresh attack surface.

PASSIVE: this reads one public JSON file. It never scans, probes or touches a
target. A pull that fails or changes shape raises SourceDegraded.
"""

import json
import logging
import urllib.error

from ..core import transaction
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.bounty_index")

INDEX_URL = (
    "https://raw.githubusercontent.com/projectdiscovery/"
    "public-bugbounty-programs/master/dist/data.json"
)
CACHE_HOURS = 6


def parse_index(body: str) -> list[dict]:
    """Parse the inventory JSON into program records.

    Returns paying programs only, each with {name, url, domains}.
    """
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise SourceDegraded(f"bounty_index: non-JSON payload ({exc})") from exc
    programs = data.get("programs") if isinstance(data, dict) else data
    if not isinstance(programs, list):
        raise SourceDegraded("bounty_index: unexpected payload shape")

    out = []
    for p in programs:
        if not isinstance(p, dict):
            continue
        paying = isinstance(p.get("bounty"), bool) and p["bounty"]
        if not paying:
            # Not a paying bounty: not a huntable target for this tool.
            continue
        name = (p.get("name") or "").strip()
        if not name:
            continue
        domains = [
            d.strip().lstrip("*.")
            for d in (p.get("domains") or [])
            if isinstance(d, str) and d.strip() and "*" not in d
        ]
        # I1: extract tags from the ProjectDiscovery JSON for the fit ranking term.
        raw_tags: list = []
        for field in ("tags", "type", "categories"):
            val = p.get(field)
            if isinstance(val, list):
                raw_tags.extend(str(t).strip().lower() for t in val if t)
            elif isinstance(val, str) and val.strip():
                raw_tags.append(val.strip().lower())
        tags = ",".join(dict.fromkeys(t for t in raw_tags if t)) or None
        out.append(
            {
                "name": name,
                "url": (p.get("url") or "").strip() or None,
                "domains": list(dict.fromkeys(domains)),
                "tags": tags,
            }
        )
    return out



def source_run(cfg):
    from datetime import datetime, timedelta, timezone

    from ..core import get_state, set_state

    # Cache: only re-pull every CACHE_HOURS; a SourceDegraded surfaces loudly.
    last = get_state("bounty_index:last_success")
    if last:
        try:
            last_dt = datetime.fromisoformat(last)
            if datetime.now(timezone.utc) - last_dt < timedelta(hours=CACHE_HOURS):
                return {"new": 0, "changed": 0, "note": "cached"}
        except ValueError:
            pass

    client = RetryingRateLimited(requests_per_min=5)
    try:
        _, body = client.get_text(INDEX_URL)
    except urllib.error.URLError as exc:
        raise SourceDegraded(f"bounty_index: cannot fetch index ({exc})") from exc

    items = parse_index(body)
    if not items:
        raise SourceDegraded("bounty_index: no paying programs parsed (layout changed?)")

    new = 0
    with transaction() as conn:
        for item in items:
            existing = conn.execute(
                "SELECT id FROM programs WHERE name=? AND source='bounty_index'",
                (item["name"][:200],),
            ).fetchone()
            if existing:
                pid = existing["id"]
            else:
                # Reuse a program already tracked by another source (e.g. the
                # manual/platforms baseline) so we never duplicate a target.
                same = conn.execute(
                    "SELECT id FROM programs WHERE name=?", (item["name"][:200],)
                ).fetchone()
                if same is not None:
                    pid = same["id"]
                else:
                    cur = conn.execute(
                        "INSERT INTO programs(name, platform, policy_url, scope_type, "
                        "hunter_count, tags, source) VALUES(?,?,?,?,?,?,?)",
                        (item["name"][:200], "web", item["url"], "multi",
                         None, item.get("tags"), "bounty_index"),
                    )
                    pid = cur.lastrowid
                    new += 1
            # I1: update tags on existing rows when we now have tag data.
            if item.get("tags"):
                conn.execute(
                    "UPDATE programs SET tags=? WHERE id=? AND (tags IS NULL OR tags='')",
                    (item["tags"], pid),
                )

            for domain in item["domains"][:25]:
                conn.execute(
                    "INSERT INTO scopes(program_id, kind, value) VALUES(?, 'domain', ?) "
                    "ON CONFLICT(program_id, kind, value) DO NOTHING",
                    (pid, domain),
                )

    set_state("bounty_index:last_success", datetime.now(timezone.utc).isoformat())
    return {"new": new, "changed": 0}


@source("bounty_index", help="ProjectDiscovery public bug-bounty programs index (paying only)")
def bounty_index(cfg):
    return source_run(cfg)


__all__ = ["bounty_index", "parse_index", "INDEX_URL"]