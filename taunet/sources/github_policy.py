"""Source: github_policy: GitHub code search for policy files.

Queries GitHub's code search API for SECURITY.md files mentioning bug-bounty
rewards or safe harbor. Parses repo, path, reward mentions and max payout.

Auth token required (A0.3). Capped at 10 req/min (config). If GitHub hits
rate limits, we surface a SourceDegraded alert on that source and the fallback
(Sourcegraph) can be wired separately.
"""

import json
import logging
import re
import urllib.error
import urllib.parse

from ..core.db import transaction
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.github_policy")

QUERIES = [
    'filename:SECURITY.md "bug bounty" reward',
    'filename:SECURITY.md "safe harbor"',
]

# Dollar-payout patterns: "$50,000" or "$50k". Group commas optionally but do
# not swallow a trailing comma that belongs to the surrounding prose.
_REWARD_RE = re.compile(
    r"\$\s*((?:\d{1,3})(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*([kmb])?",
    re.IGNORECASE,
)


def _parse_repo(full_name: str) -> tuple[str, str] | None:
    parts = full_name.split("/")
    if len(parts) >= 2:
        return parts[0], parts[1]
    return None


def _safe_raw_url(html_url: str | None) -> str | None:
    """Return a raw.githubusercontent/github raw URL, or None for non-GitHub hosts.

    Guard against SSRF: the html_url arrives from the (untrusted) search API and
    must only ever be fetched if it points at github.com infrastructure.
    """
    if not html_url:
        return None
    from urllib.parse import urlparse

    parsed = urlparse(html_url)
    host = (parsed.netloc or "").lower()
    if not (host == "github.com" or host.endswith(".github.com") or host == "raw.githubusercontent.com"):
        return None
    return html_url.replace("/blob/", "/raw/")


def _parse_rewards(text: str) -> tuple[int | None, int | None]:
    """Extract (reward_min, reward_max) in USD integers from policy text."""
    amounts = []
    for match in _REWARD_RE.finditer(text):
        try:
            num = float(match.group(1).replace(",", ""))
        except ValueError:
            continue
        suffix = (match.group(2) or "").lower()
        mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(suffix, 1)
        amounts.append(num * mult)
    if not amounts:
        return None, None
    return int(min(amounts)), int(max(amounts))


def search_github(api, token: str) -> list[dict]:
    """Run the code-search queries and yield candidate programs."""
    found = []
    for q in QUERIES:
        url = (
            "https://api.github.com/search/code"
            f"?q={urllib.parse.quote(q)}&sort=indexed&order=desc"
        )
        try:
            final, body = api.get_text(url, headers={"Authorization": f"token {token}"})
        except urllib.error.HTTPError as exc:
            # 403 = rate limit hit. Surface degraded and stop quietly.
            if exc.code == 403:
                raise SourceDegraded("github code search rate-limited (403), cap or fallback needed")
            if exc.code == 401:
                raise SourceDegraded("bad GitHub token (401)")
            raise
        data = json.loads(body)
        for item in data.get("items", []):
            repo = _parse_repo(item.get("repository", {}).get("full_name", ""))
            if not repo:
                continue
            found.append(
                {
                    "repo": "/".join(repo),
                    "path": item.get("path"),
                    "html_url": item.get("html_url"),
                    "repo_url": item.get("repository", {}).get("html_url"),
                }
            )
    return found


def source_run(cfg):
    token = cfg.github_token
    if not token:
        raise RuntimeError("GITHUB_TOKEN not set; github_policy needs a token")
    api = RetryingRateLimited(requests_per_min=cfg.github_requests_per_min)
    candidates = search_github(api, token)

    new = 0
    with transaction() as conn:
        for cand in candidates:
            name = cand["repo"]
            exists = conn.execute(
                "SELECT id FROM programs WHERE name=? AND source='github_policy'", (name,)
            ).fetchone()
            if exists:
                continue
            reward_min, reward_max = None, None
            # Resolve the SECURITY.md file to read for payouts (best effort).
            try:
                raw_url = _safe_raw_url(cand.get("html_url"))
                if raw_url:
                    final, body = api.get_text(raw_url)
                    reward_min, reward_max = _parse_rewards(body)
            except Exception:
                reward_min, reward_max = None, None
            cur = conn.execute(
                "INSERT INTO programs(name, platform, policy_url, reward_min, reward_max, "
                "scope_type, hunter_count, source) VALUES(?,?,?,?,?,?,?,?)",
                (name, "github", cand["repo_url"], reward_min, reward_max, "unknown", None,
                 "github_policy"))
            conn.execute(
                "INSERT INTO policies(program_id, raw_text, parsed_at) VALUES(?,?,datetime('now'))",
                (cur.lastrowid, f"SECURITY.md at {cand['path']}"))
            new += 1
    return {"new": new, "changed": 0}


@source("github_policy", help="GitHub code search for SECURITY.md policy files")
def github_policy(cfg):
    try:
        return source_run(cfg)
    except SourceDegraded:
        raise
    except urllib.error.HTTPError:
        raise SourceDegraded("github_policy HTTP error during policy fetch")


__all__ = ["github_policy"]