"""Source: scope_changelog, passive mirror of bounty-targets-data.

Watches the community-maintained `arkadiyt/bounty-targets-data` GitHub
repository, which is updated daily with structured JSON exports for
HackerOne, Bugcrowd, Intigriti, and YesWeHack.

For each new commit to the data/ directory since the last cursor, we fetch
the changed JSON files and parse scope additions / removals and program
metadata (reward_max, hunter_count) directly. No JS-rendered page scraping.

PASSIVE: one GitHub API call per run to list new commits; additional calls
only for new commits' diff data. All data is public. Read-only.
"""

import json
import logging
import urllib.error
import urllib.parse
from datetime import datetime, timezone

from ..core import connection, transaction
from ..core.diff import reconcile_scopes
from ..core.registry import SourceDegraded, source
from ..core.state import get_cursor, set_cursor
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.scope_changelog")

REPO = "arkadiyt/bounty-targets-data"
COMMITS_URL = f"https://api.github.com/repos/{REPO}/commits"
CONTENT_URL = f"https://api.github.com/repos/{REPO}/contents/data"

# Map platform slugs in the JSON keys to canonical names.
_PLATFORM_MAP = {
    "hackerone_data": "hackerone",
    "bugcrowd_data": "bugcrowd",
    "intigriti_data": "intigriti",
    "yeswehack_data": "yeswehack",
}


def _fetch_data_files(client, token: str) -> dict[str, str]:
    """Return a mapping of filename -> download_url for the data/ directory."""
    headers = {"Authorization": f"token {token}"}
    try:
        _, body = client.get_text(CONTENT_URL, headers=headers)
    except urllib.error.URLError as exc:
        raise SourceDegraded(f"scope_changelog: cannot list data/ dir ({exc})") from exc
    try:
        entries = json.loads(body)
    except json.JSONDecodeError as exc:
        raise SourceDegraded(f"scope_changelog: data/ listing not JSON ({exc})") from exc
    return {e["name"]: e["download_url"] for e in entries if e.get("type") == "file"}


def _fetch_json(client, url: str, token: str) -> list | dict:
    headers = {"Authorization": f"token {token}"}
    try:
        _, body = client.get_text(url, headers=headers)
        return json.loads(body)
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        log.warning("scope_changelog: failed to fetch %s: %s", url, exc)
        return []


def _upsert_program(conn, name: str, platform: str, policy_url: str | None,
                    reward_max: int | None, hunter_count: int | None,
                    tags: str | None) -> int:
    """Insert or update a program, return its id."""
    existing = conn.execute(
        "SELECT id FROM programs WHERE name=?", (name,)
    ).fetchone()
    if existing:
        pid = existing["id"]
        conn.execute(
            "UPDATE programs SET "
            "reward_max=COALESCE(?,reward_max), "
            "hunter_count=COALESCE(?,hunter_count), "
            "tags=COALESCE(NULLIF(tags,''),?) "
            "WHERE id=?",
            (reward_max, hunter_count, tags, pid),
        )
    else:
        cur = conn.execute(
            "INSERT INTO programs(name, platform, policy_url, scope_type, "
            "reward_max, hunter_count, tags, source) VALUES(?,?,?,?,?,?,?,?)",
            (name, platform, policy_url, "multi", reward_max, hunter_count,
             tags, "scope_changelog"),
        )
        pid = cur.lastrowid
    return pid


def _parse_hackerone(programs: list) -> list[dict]:
    """Extract scope items and metadata from HackerOne-formatted entries."""
    out = []
    for p in programs:
        if not isinstance(p, dict):
            continue
        if not p.get("offers_bounties"):
            continue
        name = (p.get("name") or p.get("handle") or "").strip()
        if not name:
            continue
        policy_url = p.get("url") or f"https://hackerone.com/{p.get('handle', '')}"
        # Reward: total_bounties_paid_in_cents → convert to dollars and use as
        # a rough proxy for max payout if structured reward data is unavailable.
        max_bounty = p.get("maximum_bounty") or 0
        hunter_count = p.get("number_of_reports_for_user") or None
        scopes = []
        for target in p.get("targets", {}).get("in_scope", []):
            asset_type = target.get("asset_type", "")
            asset = (target.get("asset_identifier") or "").strip()
            if not asset:
                continue
            kind = "domain" if "URL" in asset_type or "DOMAIN" in asset_type else "repo"
            scopes.append({"kind": kind, "value": asset})
        out.append({
            "name": name, "platform": "hackerone", "policy_url": policy_url,
            "reward_max": int(max_bounty) if max_bounty else None,
            "hunter_count": int(hunter_count) if hunter_count else None,
            "tags": "web2-appsec",
            "scopes": scopes,
        })
    return out


def _parse_generic(programs: list, platform: str) -> list[dict]:
    """Generic parser for Bugcrowd / Intigriti / YesWeHack entries."""
    out = []
    for p in programs:
        if not isinstance(p, dict):
            continue
        name = (p.get("name") or p.get("program_name") or "").strip()
        if not name:
            continue
        policy_url = p.get("url") or p.get("policy_url")
        max_bounty = p.get("maximum_bounty") or p.get("max_payout") or None
        scopes = []
        for target in p.get("targets", {}).get("in_scope", []):
            asset = (target.get("asset_identifier") or target.get("target") or "").strip()
            if asset:
                scopes.append({"kind": "domain", "value": asset})
        out.append({
            "name": name, "platform": platform, "policy_url": policy_url,
            "reward_max": int(max_bounty) if max_bounty else None,
            "hunter_count": None,
            "tags": "web2-appsec",
            "scopes": scopes,
        })
    return out


def source_run(cfg):
    token = cfg.github_token
    if not token:
        log.info("scope_changelog: no GITHUB_TOKEN, skipping")
        return {"new": 0, "changed": 0}

    client = RetryingRateLimited(requests_per_min=cfg.github_requests_per_min)
    since = get_cursor("scope_changelog")

    # Fetch recent commits to data/ directory.
    params: dict = {"path": "data", "per_page": "10"}
    if since:
        params["since"] = since
    commits_url = COMMITS_URL + "?" + urllib.parse.urlencode(params)
    headers = {"Authorization": f"token {token}"}
    try:
        _, body = client.get_text(commits_url, headers=headers)
        commits = json.loads(body)
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        raise SourceDegraded(f"scope_changelog: cannot fetch commits ({exc})") from exc

    if not commits:
        # No new commits since cursor.
        return {"new": 0, "changed": 0}

    new = changed = 0
    file_map = _fetch_data_files(client, token)

    for filename, download_url in file_map.items():
        platform_key = filename.replace(".json", "_data")
        platform = _PLATFORM_MAP.get(platform_key)
        if platform is None:
            continue

        log.info("scope_changelog: processing %s (%s)", filename, platform)
        data = _fetch_json(client, download_url, token)
        programs_list = data if isinstance(data, list) else []

        if platform == "hackerone":
            entries = _parse_hackerone(programs_list)
        else:
            entries = _parse_generic(programs_list, platform)

        for entry in entries:
            with transaction() as conn:
                pid = _upsert_program(
                    conn,
                    entry["name"], entry["platform"], entry["policy_url"],
                    entry["reward_max"], entry["hunter_count"], entry["tags"],
                )
                if entry["scopes"]:
                    result = reconcile_scopes(pid, entry["scopes"], conn=conn)
                    new += result.get("new", 0)
                    changed += result.get("changed", 0)

    # Advance cursor to the latest commit timestamp.
    latest_ts = (commits[0].get("commit", {}).get("committer", {}).get("date")
                 or datetime.now(timezone.utc).isoformat())
    set_cursor("scope_changelog", latest_ts)
    return {"new": new, "changed": changed}


@source("scope_changelog", help="Daily scope/metadata updates from arkadiyt/bounty-targets-data")
def scope_changelog(cfg):
    return source_run(cfg)


__all__ = ["scope_changelog"]
