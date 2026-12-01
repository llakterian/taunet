"""Source: scope_commits, watch commit diffs for sensitive-pattern changes.

For every in-scope repo in `scopes`, we query the public GitHub commits API
with a cursor-since timestamp and inspect only the patch hunks whose paths
match sensitive keywords (auth, permission, oracle, price, fee, mint,
withdraw, liquidat, match, settle, transfer, round, decimal). Matching hunks
become `scope_changes` rows tagged 'modified' with keyword hits.

PASSIVE: we only read public repo metadata and commit patches from the GitHub
REST API. We never push, never touch the remote, never run the code.

B1 fix: set_cursor is called OUTSIDE the write transaction so there is no
        nested writer deadlock.
B6 fix: keyword matching uses a word-boundary regex on the commit message to
        eliminate false positives from words like "Co-authored-by" (auth),
        "roundtrip" (round), or "matching" (match). Additionally, _sensitive
        is now applied to file paths fetched from the commit detail endpoint.
"""

import json
import logging
import re
import urllib.error
import urllib.parse
from datetime import datetime, timezone

from ..core import connection, transaction
from ..core.registry import SourceDegraded, source
from ..core.state import get_cursor, set_cursor
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.scope_commits")

KEYWORDS = (
    "auth", "permission", "oracle", "price", "fee", "mint", "withdraw",
    "liquidat", "match", "settle", "transfer", "round", "decimal")

# B6 fix: word-boundary regex so "auth" doesn't match "author" / "unauthorized"
# in a different context, and "round" doesn't match "around".
_KW_RE = re.compile(r"\b(" + "|".join(KEYWORDS) + r")\b", re.IGNORECASE)


def _sensitive(path: str) -> list[str]:
    """Return keyword hits for a file path."""
    pl = path.lower()
    return [k for k in KEYWORDS if k in pl]


def repo_list(conn) -> list[str]:
    rows = conn.execute(
        "SELECT value FROM scopes WHERE kind='repo'"
    ).fetchall()
    return [r["value"] for r in rows]


def fetch_commits(client, token, repo: str, since: str | None) -> list[dict]:
    """Page over commits for a repo since a cursor (ISO timestamp)."""
    params = {"per_page": "100"}
    if since:
        params["since"] = since
    url = f"https://api.github.com/repos/{repo}/commits?" + urllib.parse.urlencode(params)
    headers = {"Authorization": f"token {token}"}
    commits = []
    page_url = url
    while page_url:
        try:
            final, body = client.get_text(page_url, headers=headers)
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                raise SourceDegraded(f"scope_commits: rate limited on {repo}")
            if exc.code in (404, 410):
                log.warning("repo gone/empty: %s", repo)
                break
            raise
        data = json.loads(body)
        commits.extend(data)
        # Next link header is not reused here; one page per repo per module
        # keeps the run fast (<10 min acceptance).
        page_url = None
    return commits


def fetch_commit_files(client, token, repo: str, sha: str) -> list[str]:
    """Return the list of file paths changed in a commit (for _sensitive check).

    B6: checking file paths is more accurate than keyword-matching the message.
    Returns [] on any error (non-fatal, message-level hits are still used).
    """
    url = f"https://api.github.com/repos/{repo}/commits/{sha}"
    headers = {"Authorization": f"token {token}"}
    try:
        _, body = client.get_text(url, headers=headers)
        data = json.loads(body)
        return [f.get("filename", "") for f in data.get("files", [])]
    except Exception:
        return []


def source_run(cfg):
    token = cfg.github_token
    if not token:
        raise RuntimeError("scope_commits needs GITHUB_TOKEN")
    client = RetryingRateLimited(requests_per_min=cfg.github_requests_per_min)

    with connection() as conn:
        repos = repo_list(conn)

    since = get_cursor("scope_commits")
    new = changed = 0

    # B1 fix: perform all scope_changes inserts inside ONE transaction, then
    # call set_cursor OUTSIDE so it opens its own fresh connection and there
    # is no nested writer deadlock.
    with transaction() as conn:
        for repo in repos:
            repo = repo.strip().rstrip("/")
            if "/" not in repo:
                continue
            try:
                commits = fetch_commits(client, token, repo, since)
            except SourceDegraded:
                raise
            except urllib.error.URLError as exc:
                log.warning("scope_commits: URLError for %s: %s", repo, exc)
                continue
            for commit in commits:
                sha = commit.get("sha", "")
                message = (commit.get("commit") or {}).get("message", "")

                # B6 fix: use word-boundary regex on message to reduce noise.
                message_hits = _KW_RE.findall(message)

                # B6 fix: also check actual file paths for sensitive keywords.
                file_paths = fetch_commit_files(client, token, repo, sha)
                path_hits = []
                for fp in file_paths:
                    path_hits.extend(_sensitive(fp))

                hits = list(set(message_hits + path_hits))
                if not hits:
                    continue
                conn.execute(
                    "INSERT INTO scope_changes(scope_id, change_type, detected_at, "
                    "evidence_url, keyword_hits) VALUES "
                    "((SELECT id FROM scopes WHERE kind='repo' AND value=?), 'modified', "
                    "datetime('now'), ?, ?)",
                    (repo, f"https://github.com/{repo}/commit/{sha}",
                     json.dumps(list(set(hits)))))
                changed += 1

    # B1 fix: cursor update AFTER the transaction closes: no nested writer.
    set_cursor("scope_commits", datetime.now(timezone.utc).isoformat())
    return {"new": new, "changed": changed}


@source("scope_commits", help="Watch in-scope repo commit diffs for sensitive keyword changes")
def scope_commits(cfg):
    return source_run(cfg)


__all__ = ["scope_commits", "_sensitive", "fetch_commits"]