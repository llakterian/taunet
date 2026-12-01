"""Source: platforms, durable program baseline.

Durable baseline = manual `taunet import programs.csv`, plus unofficial
explorers (Immunefi explorer JSON, HackenProof list) with aggressive caching
and SourceDegraded on breakage. These are read-only public listings.
"""

import logging
import urllib.error

from ..core import transaction
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.platforms")

EXPLORERS = {
    "immunefi": "https://immunefi.com/bug-bounty/",
    "hackenproof": "https://hackenproof.com/programs",
}


def _parse_immunefi(body: str) -> list[dict]:
    """Best-effort extract of programs from Immunefi explorer page."""
    import re

    out = []
    # Look for program JSON embedded or simple anchor/name patterns.
    # The explorer is a JS app; we look for JSON-ish payloads.
    for m in re.finditer(r'"project"\s*:\s*"([^"]+)"', body):
        out.append({"name": m.group(1), "platform": "immunefi"})
    # Fallback: dedupe by name.
    seen = set()
    result = []
    for p in out:
        if p["name"] not in seen:
            seen.add(p["name"])
            result.append(p)
    return result


def _parse_hackenproof(body: str) -> list[dict]:
    import re

    names = re.findall(r"/programs/([a-z0-9\-]+)", body)
    seen, result = set(), []
    for n in names:
        title = n.replace("-", " ").title()
        if n in seen:
            continue
        seen.add(n)
        result.append({"name": title, "platform": "hackenproof", "scope_type": "web2"})
    return result


def source_run(cfg):
    # Aggressive caching: if the explorer previously succeeded, we only refresh
    # every 6 hours; a breakage raises SourceDegraded, not silent empty.
    from ..core import get_state, set_state
    from datetime import datetime, timedelta, timezone

    last = get_state("platforms:last_success")
    now_utc = datetime.now(timezone.utc)
    # B12 fix: actually enforce the 6-hour guard that was described in the
    # comment but never implemented.
    if last:
        try:
            last_dt = datetime.fromisoformat(last)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            if now_utc - last_dt < timedelta(hours=6):
                return {"new": 0, "changed": 0, "note": "cached"}
        except ValueError:
            pass
    now = now_utc.isoformat()
    client = RetryingRateLimited(requests_per_min=5)

    new = 0
    updated = 0
    for name, url in EXPLORERS.items():
        try:
            _, body = client.get_text(url)
        except (urllib.error.URLError, urllib.error.HTTPError) as exc:
            raise SourceDegraded(f"platforms: {name} unreachable ({exc})") from exc
        parser = _parse_immunefi if name == "immunefi" else _parse_hackenproof
        items = parser(body)
        if not items:
            raise SourceDegraded(f"platforms: {name} explorer returned nothing (layout changed?)")
        with transaction() as conn:
            for item in items:
                existing = conn.execute(
                    "SELECT id FROM programs WHERE name=? AND platform=?", (item["name"], name)
                ).fetchone()
                if existing:
                    updated += 1
                    continue
                conn.execute(
                    "INSERT INTO programs(name, platform, scope_type, hunter_count, source) "
                    "VALUES(?,?,?,?,?)",
                    (item["name"], name, item.get("scope_type", "unknown"), None, "platforms"))
                new += 1
        set_state("platforms:last_success", now)
    return {"new": new, "changed": updated}


@source("platforms", help="Durable baseline: manual import + unofficial explorers (cached)")
def platforms(cfg):
    return source_run(cfg)


__all__ = ["platforms", "_parse_immunefi", "_parse_hackenproof"]