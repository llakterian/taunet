"""Program classification and payment reachability.

Nothing here filters a program out. VDP programs stay fully listed and
searchable. Classification only changes what the presentation is allowed to
claim, and reachability only changes the score.
"""

from __future__ import annotations

from ..config import Researcher

#: Currencies whose payout route carries a residency or sanctions problem for
#: jurisdictions that cannot freely transact with the issuing country.
RUB = "RUB"

#: Platforms that pay in a way a crypto rail can always collect.
CRYPTO_NATIVE = {"immunefi", "cantina", "code4rena", "sherlock", "codehawks",
                 "hackenproof", "huntr"}

FIAT_HOME = {
    "KE": {"KES", "USD", "EUR", "GBP"},
    "US": {"USD"},
    "GB": {"GBP", "USD", "EUR"},
    "DE": {"EUR", "USD", "GBP"},
}


def reward_class(reward_max, verification: str) -> str:
    """PAID, VDP or UNKNOWN from what the primary page told us.

    A missing figure is not a zero. If we never measured the reward, the class
    is UNKNOWN however many times the programme page has been fetched.
    """
    if verification not in ("verified", "enriched"):
        return "UNKNOWN"
    if reward_max is None:
        return "UNKNOWN"
    try:
        ceiling = int(reward_max)
    except (TypeError, ValueError):
        return "UNKNOWN"
    return "PAID" if ceiling > 0 else "VDP"


def reachability(reward_currency, platform, kyc_required, researcher: Researcher,
                 reward_max=None) -> str:
    """REACHABLE, RESTRICTED or UNKNOWN for this researcher."""
    platform = (platform or "").lower()
    currency = (reward_currency or "").upper()
    researcher = researcher or Researcher({})

    if platform and platform in researcher.reachable_platforms:
        return "REACHABLE"
    if kyc_required == 1 and not researcher.payment_rails:
        return "RESTRICTED"
    if currency == RUB:
        # A ruble payout cannot be banked from most jurisdictions. A crypto rail
        # makes it possible at a cost, so it is a penalty and not a block.
        # An unknown profile with no stated rail is UNKNOWN, never RESTRICTED.
        if kyc_required == 1 and not researcher.payment_rails:
            return "RESTRICTED"
        if not researcher.payment_rails:
            return "UNKNOWN"
        home = FIAT_HOME.get(researcher.jurisdiction)
        if home and currency in home:
            return "REACHABLE"
        return "RESTRICTED"
    if platform in CRYPTO_NATIVE and "crypto" in researcher.payment_rails:
        return "REACHABLE"
    if not currency and not platform:
        return "UNKNOWN"
    if currency:
        home = FIAT_HOME.get(researcher.jurisdiction, set())
        if currency in home:
            return "REACHABLE"
        if any(rail in ("crypto", "stable") for rail in researcher.payment_rails):
            return "REACHABLE"
        return "UNKNOWN"
    return "UNKNOWN"


def to_usd(value: int, currency: str | None, rates: dict | None = None) -> int:
    """USD figure for ranking and display, marked indicative by the caller."""
    rates = rates or DISPLAY_RATES
    return int(round((value or 0) * rates.get((currency or "USD").upper(), 1.0)))


#: Indicative only. The rate date travels with the number in the UI.
DISPLAY_RATES = {
    "USD": 1.0, "EUR": 1.08, "GBP": 1.27, "KES": 0.0077, "RUB": 0.011,
    "CAD": 0.73, "AUD": 0.66, "CHF": 1.13, "JPY": 0.0067, "INR": 0.012,
}
RATE_DATE = "2026-12-01"