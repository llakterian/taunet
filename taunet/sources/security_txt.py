"""Source: security_txt, watch /.well-known/security.txt for new bounty hosts.

Corpus = certificate-transparency (crt.sh JSON) new certs for seeded root
domains, plus optional Tranco top sites. For each host we fetch
/.well-known/security.txt (RFC 9116) with one redirect and a short timeout
(PASSIVE: we only read the published file. We never probe ports or services).

We keep entries whose Policy or Contact mentions bounty/reward/hackerone/
immunefi/bugcrowd. New bounty-advertising hosts are surfaced as candidate
programs (source=security_txt).
"""

import json
import logging
import re
import urllib.error
import urllib.parse

from ..core import connection, transaction
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.security_txt")

BOUNTY_KEYWORDS = re.compile(
    r"bounty|reward|hackerone|immunefi|bugcrowd|bug ?bounty", re.IGNORECASE
)
RFC_FIELD = re.compile(r"^\s*(Contact|Policy|Expires|Canonical)\s*:\s*(.+)$", re.IGNORECASE)
MAX_SECURITY_TXT = 500  # hosts to check per run


def crt_sh_hosts(root: str, client: RetryingRateLimited) -> list[str]:
    """Fetch recent certificates for a root domain from crt.sh JSON API."""
    url = f"https://crt.sh/?q=%25.{urllib.parse.quote(root)}&output=json"
    _, body = client.get_text(url)
    try:
        rows = json.loads(body)
    except json.JSONDecodeError as exc:
        raise SourceDegraded(f"security_txt: crt.sh returned non-JSON for {root}") from exc
    hosts = set()
    for row in rows:
        name_value = row.get("name_value") or ""
        for name in name_value.split("\n"):
            name = name.strip().lstrip("*.")
            if name and "*" not in name:
                hosts.add(name)
    return sorted(hosts)


def parse_security_txt(raw: str) -> dict:
    """Parse RFC 9116 fields; return dict of field -> list of values."""
    fields = {}
    for line in raw.splitlines():
        m = RFC_FIELD.match(line)
        if m:
            key = m.group(1).capitalize()
            fields.setdefault(key, []).append(m.group(2).strip())
    return fields


def is_bounty(fields: dict) -> bool:
    for key in ("Policy", "Contact"):
        for value in (fields.get(key) or []):
            if BOUNTY_KEYWORDS.search(value):
                return True
    return False


def fetch_security_txt(client, host: str) -> dict:
    """Fetch /.well-known/security.txt honoring a single redirect."""
    url = f"https://{host}/.well-known/security.txt"
    try:
        final, body = client.get_text(url)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 403):
            return {}
        raise
    except Exception:
        return {}
    return parse_security_txt(body)


def source_run(cfg):
    roots = cfg.security_txt_roots
    if not roots and cfg.tranco_top <= 0:
        return {"new": 0, "changed": 0, "note": "no roots configured"}

    client = RetryingRateLimited(requests_per_min=10)
    hosts = []
    for root in roots:
        try:
            hosts.extend(crt_sh_hosts(root, client))
        except (SourceDegraded, urllib.error.URLError):
            log.warning("crt.sh failed for %s; skipping", root)
    if cfg.tranco_top > 0:
        try:
            hosts.extend(_tranco_hosts(client, cfg.tranco_top))
        except Exception:
            log.warning("tranco fetch failed; continuing")

    hosts = _dedupe_hosts(hosts)[:MAX_SECURITY_TXT]

    with connection() as conn:
        existing = {
            r["value"] for r in conn.execute("SELECT value FROM scopes WHERE kind='domain'")
        }

    new = 0
    with transaction() as conn:
        for host in hosts:
            if host in existing:
                continue
            fields = fetch_security_txt(client, host)
            if not fields or not is_bounty(fields):
                continue
            contact = (fields.get("Contact") or [None])[0]
            policy = (fields.get("Policy") or [None])[0]
            name = host
            reward_max = _reward_from_policy(fields.get("Policy") or [])
            exists = conn.execute(
                "SELECT id FROM programs WHERE name=? AND source='security_txt'", (name,)
            ).fetchone()
            if exists:
                continue
            cur = conn.execute(
                "INSERT INTO programs(name, platform, policy_url, reward_max, scope_type, "
                "hunter_count, source) VALUES(?,?,?,?,?,?,?)",
                (name, "security_txt", policy, reward_max, "domain", None, "security_txt"))
            conn.execute(
                "INSERT INTO scopes(program_id, kind, value) VALUES(?,?,?)",
                (cur.lastrowid, "domain", host))
            new += 1

    return {"new": new, "changed": 0}


def _dedupe_hosts(hosts) -> list[str]:
    seen = set()
    out = []
    for h in hosts:
        h = h.lower()
        if h and h not in seen:
            seen.add(h)
            out.append(h)
    return out


def _reward_from_policy(policies: list[str]) -> int | None:
    for text in policies:
        m = re.search(r"\$\s*([\d,]+)", text)
        if m:
            try:
                return int(m.group(1).replace(",", ""))
            except ValueError:
                return None
    return None


def _tranco_hosts(client, top: int) -> list[str]:
    url = "https://tranco-list.eu/top-1m.csv.zip"
    import io
    import urllib.request
    import zipfile

    # B7 fix: download as raw bytes: the ZIP format is binary and cannot
    # survive a UTF-8 decode/re-encode round-trip via get_text().
    req = urllib.request.Request(url, headers={"User-Agent": client.user_agent})
    with urllib.request.urlopen(req, timeout=client.timeout) as resp:
        bio = io.BytesIO(resp.read(10 * 1024 * 1024))  # 10 MiB cap
    with zipfile.ZipFile(bio) as zf:
        name = zf.namelist()[0]
        text = zf.read(name).decode("latin-1", errors="replace")
    hosts = []
    for i, line in enumerate(text.splitlines()[: top * 2]):
        parts = line.split(",")
        if len(parts) >= 2:
            hosts.append(parts[1])
            if len(hosts) >= top:
                break
    return hosts


@source("security_txt", help="Watch /.well-known/security.txt for new bounty hosts")
def security_txt(cfg):
    return source_run(cfg)


__all__ = ["security_txt", "parse_security_txt", "is_bounty", "fetch_security_txt"]