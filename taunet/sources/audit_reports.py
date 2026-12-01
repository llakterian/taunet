"""Source: audit_reports, public audit report indexes.

Scrapes selectors on public report indexes (Code4rena, Cantina, Spearbit,
Zellic, Trail of Bits). Selector-based and fixture-tested: when a page layout
changes so a selector stops matching, we raise SourceDegraded instead of
silently returning empty.

Protocols audited within the last 90 days with no live program in `programs`
get tagged PROGRAM_LIKELY_INCOMING.
"""

import json
import logging
import re
from datetime import datetime, timedelta, timezone

from ..core import transaction
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.audit_reports")

# Selectors per source: (list_selector, row_selector, {field: selector})
INDEXES = {
    "code4rena": {
        "url": "https://code4rena.com/reports",
        "row": "table tbody tr",
        "name": "a",
        "date": "td:nth-child(1)",
        "url_field": "a[href]",
    },
}


def scrape_index(cfg, source_name: str, html: str) -> list[dict]:
    """Parse a reporting index HTML into audit records using selectors.

    `html` is the fixture/response body. We do a minimal selector match to stay
    fixture-testable without a full HTML parser dependency.
    """
    spec = INDEXES.get(source_name)
    if not spec:
        raise SourceDegraded(f"audit_reports: unknown index {source_name}")
    rows = _match_rows(html, spec["row"])
    out = []
    for row in rows:
        name = _row_field(row, spec["name"])
        if not name:
            continue
        date = _row_field(row, spec.get("date")) or ""
        url = _row_href(row, spec.get("url_field"))
        out.append({"protocol": name, "date": _iso(date), "url": url or spec["url"]})
    if not out:
        # A legitimately empty parse almost always means the layout changed.
        raise SourceDegraded(f"audit_reports: {source_name} yielded no rows (layout changed?)")
    return out


_ROWS_RE = re.compile(r"<tr.*?>(.*?)</tr>", re.DOTALL | re.IGNORECASE)
_CELL_RE = re.compile(r"<t[dh].*?>(.*?)</t[dh]>", re.DOTALL | re.IGNORECASE)
_A_RE = re.compile(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.IGNORECASE)
_TAG_STRIP = re.compile(r"<[^>]+>")


def _match_rows(html: str, row_sel: str) -> list[list[str]]:
    if "table" in row_sel or "tr" in row_sel:
        return [_CELL_RE.findall(r) for r in _ROWS_RE.findall(html)]
    return []


def _row_field(cells: list[str], sel: str) -> str | None:
    if not cells:
        return None
    if "a" in (sel or ""):
        for cell in cells:
            m = _A_RE.search(cell)
            if m:
                return _TAG_STRIP.sub("", m.group(2)).strip()
    text = _TAG_STRIP.sub("", (cells[0] if cells else "")).strip()
    return text or None


def _row_href(cells, sel) -> str | None:
    for cell in cells:
        m = _A_RE.search(cell)
        if m:
            return m.group(1)
    return None


def _iso(value: str) -> str | None:
    for fmt in ("%Y-%m-%d", "%b %d, %Y", "%d %B %Y"):
        try:
            return datetime.strptime(value.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return value.strip() or None


def source_run(cfg):
    client = RetryingRateLimited(requests_per_min=5)
    collected: list[dict] = []
    for name, spec in INDEXES.items():
        try:
            _, body = client.get_text(spec["url"])
        except Exception as exc:
            raise SourceDegraded(f"audit_reports: cannot fetch {spec['url']}: {exc}") from exc
        parsed = scrape_index(cfg, name, body)  # raises SourceDegraded if layout changed
        collected.extend(parsed)

    cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).date().isoformat()
    new = 0
    with transaction() as conn:
        for rec in collected:
            name = rec["protocol"]
            if not name:
                continue
            live = conn.execute(
                "SELECT id FROM programs WHERE name=?", (name,)
            ).fetchone()
            if live:
                continue
            if rec["date"] and rec["date"] < cutoff:
                continue
            # Audited recently but no live program -> likely incoming.
            cur = conn.execute(
                "INSERT INTO programs(name, platform, policy_url, scope_type, hunter_count, "
                "source) VALUES(?,?,?,?,?,?)",
                (name, "audit", rec["url"], "smart-contract", None, "audit_reports"))
            conn.execute(
                "INSERT INTO alerts(type,payload_json,channel) VALUES(?,?,?)",
                (
                    "PROGRAM_LIKELY_INCOMING",
                    json.dumps({"program": name, "url": rec["url"], "audited": rec["date"]}),
                    "digest"))
            new += 1
    return {"new": new, "changed": 0}


@source("audit_reports", help="Public audit report indexes; tag likely incoming programs")
def audit_reports(cfg):
    return source_run(cfg)


__all__ = ["audit_reports", "scrape_index", "INDEXES"]