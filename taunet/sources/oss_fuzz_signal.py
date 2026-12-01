"""Source: oss_fuzz_signal, early "about to launch" pre-signal via OSS-Fuzz.

Watches https://github.com/google/oss-fuzz/commits/master?path=projects/
for new project directories added in the last 30 days. A new entry means a
project joined OSS-Fuzz, which is a strong maturity signal, bug bounties
often follow within 60-90 days.

New projects with no existing program in the DB are inserted as
source='oss_fuzz_signal' so they appear in the digest as early leads.

PASSIVE: one GitHub API call per run. Public repo, read-only.
"""

import json
import logging
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone

from ..core import transaction
from ..core.db import connection
from ..core.registry import SourceDegraded, source
from ..core.state import get_cursor, set_cursor
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.oss_fuzz_signal")

UTC = timezone.utc
REPO = "google/oss-fuzz"
COMMITS_URL = f"https://api.github.com/repos/{REPO}/commits"
# Only alert if the project is younger than this many days.
MAX_AGE_DAYS = 30


def source_run(cfg):
    token = cfg.github_token
    if not token:
        log.info("oss_fuzz_signal: no GITHUB_TOKEN, skipping")
        return {"new": 0, "changed": 0}

    client = RetryingRateLimited(requests_per_min=cfg.github_requests_per_min)
    since = get_cursor("oss_fuzz_signal") or (
        datetime.now(UTC) - timedelta(days=MAX_AGE_DAYS)
    ).isoformat()

    params = {"path": "projects", "per_page": "30", "since": since}
    url = COMMITS_URL + "?" + urllib.parse.urlencode(params)
    headers = {"Authorization": f"token {token}"}

    try:
        _, body = client.get_text(url, headers=headers)
        commits = json.loads(body)
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        raise SourceDegraded(f"oss_fuzz_signal: cannot fetch commits ({exc})") from exc

    if not commits:
        return {"new": 0, "changed": 0}

    # Extract newly added project names from commit messages / file lists.
    new = 0
    cutoff = datetime.now(UTC) - timedelta(days=MAX_AGE_DAYS)

    for commit in commits:
        commit_date_str = (
            commit.get("commit", {}).get("committer", {}).get("date") or ""
        )
        try:
            commit_dt = datetime.fromisoformat(commit_date_str.replace("Z", "+00:00"))
        except ValueError:
            continue
        if commit_dt < cutoff:
            continue

        sha = commit.get("sha", "")
        message = (commit.get("commit") or {}).get("message", "")

        # Fetch the commit detail to get added file paths.
        detail_url = f"https://api.github.com/repos/{REPO}/commits/{sha}"
        try:
            _, detail_body = client.get_text(detail_url, headers=headers)
            detail = json.loads(detail_body)
        except Exception:
            continue

        for file_entry in detail.get("files", []):
            filename = file_entry.get("filename", "")
            status = file_entry.get("status", "")
            # Only care about newly added top-level project directories.
            if status != "added" or not filename.startswith("projects/"):
                continue
            parts = filename.split("/")
            if len(parts) < 2:
                continue
            project_name = parts[1]
            if not project_name:
                continue

            # Check whether we already track a program with this name.
            with connection() as conn:
                existing = conn.execute(
                    "SELECT id FROM programs WHERE name=? OR name LIKE ?",
                    (project_name, f"%{project_name}%"),
                ).fetchone()
            if existing:
                log.debug("oss_fuzz_signal: %s already tracked (id=%d)", project_name, existing["id"])
                continue

            # Insert as an early-lead program.
            commit_url = f"https://github.com/{REPO}/commit/{sha}"
            with transaction() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO programs("
                    "name, platform, policy_url, scope_type, source, added_at"
                    ") VALUES(?,?,?,?,?,datetime('now'))",
                    (project_name, "oss-fuzz", commit_url,
                     "oss_fuzz_incoming", "oss_fuzz_signal"),
                )
            log.info("oss_fuzz_signal: new project %s (from commit %s)", project_name, sha[:8])
            new += 1

    # Advance cursor.
    latest_ts = (commits[0].get("commit", {}).get("committer", {}).get("date")
                 or datetime.now(UTC).isoformat())
    set_cursor("oss_fuzz_signal", latest_ts)
    return {"new": new, "changed": 0}


@source("oss_fuzz_signal", help="Early 'bounty incoming' signal via new OSS-Fuzz project additions")
def oss_fuzz_signal(cfg):
    return source_run(cfg)


__all__ = ["oss_fuzz_signal"]
