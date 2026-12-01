"""Source: secret_scan, trufflehog wrapper on shallow clones of public repos.

For in-scope orgs'/repos' PUBLIC repos, run `trufflehog filesystem` on a
depth-1 shallow clone. Findings go to `secret_hits` with status UNREVIEWED.
We NEVER exploit, NEVER connect with the credential, NEVER push anywhere.

trufflehog must be installed (`pip install trufflehog` or a `trufflehog`
binary on PATH). If it is missing, we fail loud (SourceDegraded), not silent.
"""

import json
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..core import connection, transaction
from ..core.registry import SourceDegraded, source

log = logging.getLogger("taunet.secret_scan")

MAX_CLONE_MB = 100


def clone_depth1(repo: str, dest: Path):
    """Shallow, depth-1 clone of a PUBLIC repo (read-only; never push)."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError(f"unsafe repo identifier: {repo!r}")
    url = f"https://github.com/{repo}.git"
    cmd = ["git", "clone", "--depth", "1", "--quiet", url, str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"clone failed for {repo}: {proc.stderr.strip()[:200]}")
    # B16 fix: enforce the MAX_CLONE_MB limit that was defined but never used.
    size_mb = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file()) / (1024 * 1024)
    if size_mb > MAX_CLONE_MB:
        raise RuntimeError(
            f"clone of {repo} is {size_mb:.0f} MiB > MAX_CLONE_MB={MAX_CLONE_MB}; skipping"
        )



def run_trufflehog(path: Path) -> list[dict]:
    """Run trufflehog filesystem mode over a clone; return findings JSON."""
    if shutil.which("trufflehog") is None:
        raise SourceDegraded("secret_scan: trufflehog not installed")
    proc = subprocess.run(
        ["trufflehog", "filesystem", "--json", "--no-update", str(path)],
        capture_output=True,
        text=True,
        timeout=600)
    findings = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        findings.append(rec)
    return findings


def repos_to_scan() -> list[str]:
    from ..core import connection as _conn

    with _conn() as conn:
        rows = conn.execute("SELECT value FROM scopes WHERE kind='repo'").fetchall()
    return [r["value"] for r in rows]


def source_run(cfg):
    repos = repos_to_scan()
    new = 0
    with transaction() as conn:
        for repo in repos:
            with tempfile.TemporaryDirectory(prefix="taunet-") as tmp:
                dest = Path(tmp)
                try:
                    clone_depth1(repo, dest)
                except Exception as exc:
                    log.warning("secret_scan: skip %s (%s)", repo, exc)
                    continue
                findings = run_trufflehog(dest)
            for f in findings:
                repo_name = f.get("Repository", "file") or repo
                path = f.get("Path") or f.get("DetectorName") or "unknown"
                rule = f.get("DetectorName") or f.get("Rule", "unknown")
                secret = f.get("Raw", "") or f.get("Secret", "")
                verified = 1 if f.get("Verified") else 0
                # I10 fix: INSERT OR IGNORE prevents re-inserting the same
                # (repo, path, rule) finding on every scan of the same commit.
                cur = conn.execute(
                    "INSERT OR IGNORE INTO secret_hits(repo, path, rule, verified_bool, status) "
                    "VALUES(?,?,?,?,?)",
                    (repo_name, path, rule, verified, "UNREVIEWED"))
                # Only count a genuine new find (lastrowid is non-zero on insert).
                if cur.lastrowid:
                    new += 1

    return {"new": new, "changed": 0}


@source("secret_scan", help="trufflehog on shallow clones of public in-scope repos")
def secret_scan(cfg):
    return source_run(cfg)


__all__ = ["secret_scan", "clone_depth1", "run_trufflehog"]