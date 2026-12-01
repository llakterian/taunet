"""Payment terms extraction.

A $50,000 award in a vesting third-party token is not $50,000. These fields
surface what the policy text actually promises, and flag combinations that
materially reduce expected value.
"""

from __future__ import annotations

import re
from typing import Any

KYC_RE = re.compile(r"\b(kyc|know your customer|identity verification|"
                    r"tax form|w-9|w-8ben)\b", re.IGNORECASE)
VESTING_RE = re.compile(
    r"\b(vesting|vested|locked for|cliff|lockup|token unlock|"
    r"linear release|paid over \d+ (?:months|weeks))\b", re.IGNORECASE)
VEST_SCHEDULE_RE = re.compile(r"\b\d{1,2}\s*(?:months?|weeks?|quarters?|years?)\b")
GOVERNANCE_RE = re.compile(r"\b(governance token|native token|token reward|"
                           r"paid in .{0,20}tokens?|token payout)\b", re.IGNORECASE)
STABLE_RE = re.compile(r"\b(usdc|usdt|dai|stablecoin)\b", re.IGNORECASE)
SLA_RE = re.compile(
    r"(?:respond|reply|triage|acknowledge)[^.\n]{0,60}?"
    r"(\d{1,3}\s*(?:hours?|business days?|days?|weeks?))", re.IGNORECASE)
DISPUTE_RE = re.compile(
    r"\b(appeal|dispute|mediator|arbitration|escalation|reopen the case)\b",
    re.IGNORECASE)
NEGATION_RE = re.compile(r"\b(no|not|without)\s+(?:\w+\s+){0,2}$", re.IGNORECASE)

FLAG_NONE = None
FLAG_TERMS_INCOMPLETE = "TERMS_INCOMPLETE"
FLAG_NO_ARBITER = "NO_ARBITER"


def _dispute_process(text: str):
    """1 when a dispute route exists, 0 when it is explicitly ruled out."""
    for m in DISPUTE_RE.finditer(text):
        before = text[max(0, m.start() - 24):m.start()]
        if NEGATION_RE.search(before):
            return 0
        return 1
    return None


def parse_pay_terms(body: str) -> dict[str, Any]:
    """Read payment terms out of the visible text of a policy page."""
    text = body or ""
    kyc = 1 if KYC_RE.search(text) else None
    vesting = "none"
    if VESTING_RE.search(text):
        sched = VEST_SCHEDULE_RE.search(text)
        vesting = sched.group(0) if sched else "schedule not stated"
    if GOVERNANCE_RE.search(text):
        payout_asset = "governance_token"
    elif STABLE_RE.search(text):
        payout_asset = "stable"
    elif re.search(r"\b(bank transfer|wire|sepa|mpesa|paypal)\b", text, re.IGNORECASE):
        payout_asset = "fiat"
    else:
        payout_asset = None
    sla_m = SLA_RE.search(text)
    response_sla = sla_m.group(1).strip() if sla_m else None
    dispute = _dispute_process(text)
    return {
        "kyc_required": kyc,
        "vesting": vesting,
        "payout_asset": payout_asset,
        "response_sla": response_sla,
        "dispute_process": dispute,
    }


def terms_flag(terms: dict[str, Any], platform: str | None) -> str | None:
    """Flag what reduces expected value."""
    if terms.get("payout_asset") == "governance_token" and \
            terms.get("vesting") in ("schedule not stated", "schedule not stated"):
        return FLAG_TERMS_INCOMPLETE
    if terms.get("payout_asset") == "governance_token" and \
            terms.get("vesting") not in (None, "none"):
        if not re.search(r"\d", str(terms.get("vesting"))):
            return FLAG_TERMS_INCOMPLETE
    if terms.get("dispute_process") is None and not (platform or "").strip():
        return FLAG_NO_ARBITER
    return FLAG_NONE


__all__ = ["parse_pay_terms", "terms_flag", "FLAG_TERMS_INCOMPLETE",
           "FLAG_NO_ARBITER"]