"""Source: bountyindex_enrich: free reward and policy enrichment.

The public bounty.index program pages embed a machine readable raw source
payload. It carries the primary platform URL, reward ceilings, currency, status
and in-scope targets. This source reads that payload for programs discovered
through the RSS feeds, fills the sparse columns and clears the 'unverified'
flag once the primary URL is known.

No paid API is used. Reads are passive GETs through the shared rate limited
client, capped per run, and a missing page is skipped rather than treated as a
failure of the whole source.
"""

from __future__ import annotations

import html
import json
import logging
import re
import urllib.error
from datetime import datetime, timezone

from ..core import connection, get_state, set_state, transaction
from ..config import load_researcher
from ..core.classify import RATE_DATE, reachability, reward_class, to_usd
from ..core.events import normalise_title, record_snapshot, visible_text
from ..core.payterms import parse_pay_terms, terms_flag
from ..core.registry import SourceDegraded, source
from ._http import RetryExhausted, RetryingRateLimited

log = logging.getLogger("taunet.bountyindex_enrich")

PAYLOAD_RE = re.compile(
    r"raw source payload</summary><pre[^>]*>(.*?)</pre>", re.DOTALL | re.IGNORECASE
)
SAFE_HARBOR_RE = re.compile(r"safe harbor\s+(yes|no|unknown)", re.IGNORECASE)
REWARD_RE = re.compile(r"(?:up to|max reward)\s*\$\s*([0-9][0-9.,]*)\s*([KMB]?)\b", re.IGNORECASE)
MAX_PER_RUN = 10

# Approximate USD equivalents. Used only for the log scale in the ranker and
# the digest figure. The original currency is kept in reward_currency.
RATES = {
    "USD": 1.0, "EUR": 1.08, "GBP": 1.27, "CAD": 0.73, "AUD": 0.66,
    "INR": 0.012, "JPY": 0.0067, "CHF": 1.13, "SEK": 0.095, "PLN": 0.25,
}


def parse_program_page(body: str) -> dict | None:
    """Extract the embedded payload and visible signals from a program page."""
    m = PAYLOAD_RE.search(body)
    if not m:
        return None
    try:
        payload = json.loads(html.unescape(m.group(1)))
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None

    visible = re.sub(r"<[^>]+>", " ", body)
    visible = re.sub(r"\s+", " ", html.unescape(visible))
    sh = SAFE_HARBOR_RE.search(visible)
    safe_harbor = None
    if sh:
        word = sh.group(1).lower()
        safe_harbor = 1 if word == "yes" else 0 if word == "no" else None

    model = "vdp" if re.search(r"\bvdp\b", visible[:1200], re.IGNORECASE) else "bounty"
    ceiling = _bounty_value(payload.get("max_bounty"))
    currency = _currency(payload.get("max_bounty"))
    rub = payload.get("maxBountyRub")
    if isinstance(rub, (int, float)) and rub and (ceiling <= 0 or currency != "RUB"):
        # Standoff pays in roubles. Keep the figure and the currency so a
        # profile can mark the payout RESTRICTED instead of treating it as USD.
        ceiling = int(rub)
        currency = "RUB"
    if ceiling <= 0:
        money = REWARD_RE.search(visible)
        if money:
            ceiling = _money(money.group(1), money.group(2))
            currency = "USD"
    kyc = payload.get("kyc")
    return {
        "name": normalise_title(str(payload.get("name") or "")),
        "primary_url": (payload.get("url") or "").strip() or None,
        "status": (payload.get("status") or "").strip() or None,
        "max_value": ceiling,
        "min_value": _bounty_value(payload.get("min_bounty")),
        "currency": currency,
        "kyc": 1 if kyc is True else 0 if kyc is False else None,
        "launch_date": payload.get("launchDate") or None,
        "safe_harbor": safe_harbor,
        "model": model,
        "targets": [
            str(t.get("endpoint") or "").strip()
            for t in (payload.get("targets") or {}).get("in_scope", [])
            if isinstance(t, dict) and t.get("endpoint")
        ][:25],
        "raw": payload,
    }


def _bounty_value(node) -> int:
    if isinstance(node, dict):
        try:
            return max(0, int(node.get("value") or 0))
        except (TypeError, ValueError):
            return 0
    return 0


def _currency(node) -> str | None:
    if isinstance(node, dict) and node.get("currency"):
        return str(node["currency"]).upper()
    return None


def _money(raw: str, suffix: str) -> int:
    """Turn '2.5' + 'M' from a visible page into an integer."""
    try:
        value = float(raw.replace(",", ""))
    except ValueError:
        return 0
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(suffix.upper(), 1)
    return int(value * mult)


def to_usd(value: int, currency: str | None) -> int:
    return int(round(value * RATES.get((currency or "USD").upper(), 1.0)))


def _platform_from_url(url: str) -> str:
    host = re.sub(r"^https?://", "", url or "").split("/")[0].lower()
    for name in ("immunefi", "hackerone", "huggingface", "intigriti", "yeswehack",
                 "bugcrowd", "hackenproof", "cantina", "sherlock", "code4rena",
                 "codehawks", "huntr", "standoff"):
        if name in host:
            return name
    return ""


def choose_targets(cfg, limit: int = MAX_PER_RUN) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, name, policy_url FROM programs "
            "WHERE policy_url LIKE '%bountyindex.in/programs/%' "
            "AND (verification='unverified' OR reward_max IS NULL) "
            "ORDER BY added_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


@source("bountyindex_enrich", help="Free reward and primary URL enrichment from bounty.index program pages")
def bountyindex_enrich(cfg):
    last = get_state("bountyindex_enrich:last_success")
    if last:
        try:
            from datetime import timedelta
            if datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(minutes=5):
                return {"new": 0, "changed": 0, "note": "cached"}
        except ValueError:
            pass

    targets = choose_targets(cfg)
    if not targets:
        set_state("bountyindex_enrich:last_success", datetime.now(timezone.utc).isoformat())
        return {"new": 0, "changed": 0, "note": "nothing to enrich"}

    client = RetryingRateLimited(requests_per_min=6)
    enriched = 0
    for row in targets:
        url = row["policy_url"]
        try:
            _, body = client.get_text(url)
        except (urllib.error.URLError, OSError, RetryExhausted) as exc:
            log.debug("enrich: %s unreachable: %s", url, exc)
            continue
        item = parse_program_page(body)
        if not item:
            continue
        # A page with no published reward is still a page: it tells us the
        # primary URL, the scope, the KYC rule and that the reward is a
        # disclosure only arrangement. Only a page we cannot read at all is
        # skipped.
        usd_max = to_usd(item["max_value"], item["currency"])
        verification = "verified" if item["primary_url"] else "enriched"
        policy_url = item["primary_url"] or row["policy_url"]
        terms = parse_pay_terms(visible_text(body))
        cls = reward_class(usd_max, verification)
        reach = reachability(item["currency"], _platform_from_url(policy_url),
                             item["kyc"], load_researcher(), usd_max)
        original = (f"{item['max_value']} {item['currency']} as of {RATE_DATE}"
                    if (item["currency"] or "USD").upper() != "USD" else None)
        with transaction() as conn:
            conn.execute(
                "UPDATE programs SET reward_min=?, reward_max=?, reward_currency=?, "
                "policy_url=?, verification=?, safe_harbor=?, program_model=?, "
                "kyc_required=COALESCE(?, kyc_required), "
                "launch_date=COALESCE(?, launch_date), "
                "reward_class=?, payment_reachability=?, max_payout_original=?, "
                "payout_asset=?, vesting=?, response_sla=?, dispute_process=?, "
                "terms_flag=? WHERE id=?",
                (to_usd(item["min_value"], item["currency"]), usd_max,
                 item["currency"], policy_url, verification, item["safe_harbor"],
                 item["model"], item["kyc"], item["launch_date"],
                 cls, reach, original,
                 terms["payout_asset"], terms["vesting"], terms["response_sla"],
                 terms["dispute_process"], terms_flag(terms, item["model"]),
                 row["id"]),
            )
            for endpoint in item["targets"]:
                kind = "wildcard" if endpoint.startswith("*.") else "domain"
                conn.execute(
                    "INSERT INTO scopes(program_id, kind, value) VALUES(?,?,?) "
                    "ON CONFLICT(program_id, kind, value) DO NOTHING",
                    (row["id"], kind, endpoint.lstrip("*.")),
                )
        record_snapshot(row["id"], "bountyindex_enrich", item["raw"])
        enriched += 1
    set_state("bountyindex_enrich:last_success", datetime.now(timezone.utc).isoformat())
    if enriched == 0 and len(targets) >= 3:
        raise SourceDegraded("bountyindex_enrich: no program page could be parsed")
    return {"new": 0, "changed": enriched}


__all__ = ["bountyindex_enrich", "parse_program_page", "to_usd"]
