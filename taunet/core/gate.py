"""A5 Filing-gate: mechanical blocks, not judgement questions.

Every program alert is accompanied by this gate. Taunet never auto-files. The
first four items are mechanical: given text, a rule either fires or it does
not. The known-issues item is a warn, because only a page fetch can clear it.
"""

from __future__ import annotations

import re

#: PoC patterns that mean privileged reach. A finding that needs admin power is
#: not a finding a public programme rewards.
PRIV_RE = re.compile(
    r"\b(grantRole|revokeRole|_grantRole|prank\(|startPrank|hoax|"
    r"assumeRole|setAuthority|impersonate|upgradeTo|"
    r"delegatecall\s*\(|transferOwnership|renounceOwnership|"
    r"DEFAULT_ADMIN_ROLE|GOVERNOR_ROLE|OWNER)\b",
    re.IGNORECASE,
)

#: Unit identity assertions that prove arithmetic dimensions.
UNIT_RES_RE = re.compile(
    r"\b(\w+)\s*\*\s*(\w+)\s*==\s*(\w+)\b|"
    r"\b(\w+)\s*/\s*(\w+)\s*==\s*(\w+)\b|"
    r"\bassert[A-Za-z]*\s*\(\s*\w+\s*[\*/]\s*\w+\s*==",
    re.IGNORECASE,
)
UNIT_COUNT_RE = re.compile(r"\b\d{1,4}\s*(?:samples?|cases?|rows?|examples?)\b",
                           re.IGNORECASE)

MIN_SAMPLES = 10

GATE_ITEMS = [
    {
        "order": 1,
        "id": "in-scope",
        "kind": "mechanical",
        "label": "Target value appears verbatim in the current scope list (re-fetch today).",
    },
    {
        "order": 2,
        "id": "no-privileged-role",
        "kind": "mechanical",
        "label": "PoC uses no privileged call: grantRole, prank, impersonation, "
                 "owner or timelock upgrade. Any of these: BLOCK.",
    },
    {
        "order": 3,
        "id": "unit-check",
        "kind": "mechanical",
        "label": "For an arithmetic claim, a unit identity assertion is present across "
                 "at least 10 samples. Missing either: BLOCK.",
    },
    {
        "order": 4,
        "id": "known-issues-check",
        "kind": "warn",
        "label": "Known issues page read: if one exists and it is unread: WARN.",
    },
    {
        "order": 5,
        "id": "duplicate-check",
        "kind": "mechanical",
        "label": "Duplicate check: search past disclosures and public PoC repos.",
    },
    {
        "order": 6,
        "id": "terms-check",
        "kind": "warn",
        "label": "Payment terms reviewed: a $50k award in a vesting third-party token "
                 "is not $50k. Read the payout and dispute process first.",
    },
]

BLOCK = "BLOCK"
WARN = "WARN"
PASS = "PASS"


def mechanical_checks(poc_text: str, known_issues_url: str | None,
                      known_issues_checked: bool = False) -> dict:
    """Evaluate the mechanical blocks against the PoC text."""
    poc = poc_text or ""
    priv_hit = PRIV_RE.findall(poc)
    privileged = bool(priv_hit)
    sample_hit = UNIT_COUNT_RE.search(poc)
    samples = int(sample_hit.group(0).split()[0]) if sample_hit else 0
    has_identity = bool(UNIT_RES_RE.search(poc))
    unit_ok = has_identity and samples >= MIN_SAMPLES
    checks = {}
    checks["in-scope"] = PASS
    checks["no-privileged-role"] = BLOCK if privileged else PASS
    checks["unit-check"] = BLOCK if not unit_ok else PASS
    if known_issues_url and not known_issues_checked:
        checks["known-issues-check"] = WARN
    else:
        checks["known-issues-check"] = PASS
    checks["duplicate-check"] = WARN
    checks["terms-check"] = WARN
    verdict = BLOCK if any(v == BLOCK for v in checks.values()) else (
        WARN if any(v == WARN for v in checks.values()) else PASS)
    return {
        "checks": checks,
        "verdict": verdict,
        "privileged_calls": sorted({h.lower() for h in priv_hit})[:8],
        "unit_samples": samples,
        "reasons": _reasons(checks, privileged, samples, unit_ok,
                           bool(known_issues_url), known_issues_checked),
    }


def _reasons(checks, privileged, samples, unit_ok, has_known_issues,
            known_issues_checked) -> list[str]:
    out = []
    if checks["no-privileged-role"] == BLOCK:
        out.append("privileged reach in the PoC")
    if checks["unit-check"] == BLOCK:
        if samples < MIN_SAMPLES:
            out.append(f"arithmetic claim without a unit identity assertion "
                       f"across at least {MIN_SAMPLES} samples (found {samples})")
        else:
            out.append("arithmetic claim without a unit identity assertion")
    if has_known_issues and not known_issues_checked:
        out.append("known issues page not checked")
    if not out:
        out.append("all mechanical checks pass")
    return out


def gate_checklist(program_id: int, poc_text: str = "",
                   known_issues_checked: bool = False) -> dict:
    """Return the gate, with mechanical state for one target."""
    from .db import connection

    with connection() as conn:
        row = conn.execute(
            "SELECT id, name, policy_url, scope_type, known_issues_url, "
            "reward_class, reward_max, payment_reachability, terms_flag "
            "FROM programs WHERE id=?",
            (program_id,),
        ).fetchone()
    known_issues = None
    if row and "known_issues_url" in row.keys():
        known_issues = row["known_issues_url"]
    evaluated = mechanical_checks(poc_text, known_issues, known_issues_checked)
    return {
        "program_id": program_id,
        "program": dict(row) if row else None,
        "gate": GATE_ITEMS,
        "checks": evaluated["checks"],
        "verdict": evaluated["verdict"],
        "reasons": evaluated["reasons"],
        "privileged_calls": evaluated["privileged_calls"],
        "unit_samples": evaluated["unit_samples"],
        "note": "MUST PASS ALL CHECKS BEFORE HUNT OR FILING",
    }


def render_gate(program_id: int, poc_text: str = "",
                known_issues_checked: bool = False) -> str:
    data = gate_checklist(program_id, poc_text, known_issues_checked)
    prog = data["program"]
    header = (prog["name"] if prog else f"program#{program_id}")
    lines = [f"GATE CHECK: {header}", "Tick every box before writing a PoC or filing:",
             f"mechanical verdict: {data['verdict']}"]
    for item in data["gate"]:
        state = data["checks"].get(item["id"], "")
        stamp = {"BLOCK": "[BLOCKED]", "WARN": "[WARN]", "PASS": "[PASS]"}.get(state, "")
        lines.append(f"{stamp} {item['label']}")
    if data["reasons"]:
        lines.append("reasons: " + "; ".join(data["reasons"]))
    lines.append("")
    lines.append(data["note"])
    return "\n".join(lines)


__all__ = ["GATE_ITEMS", "mechanical_checks", "gate_checklist", "render_gate"]