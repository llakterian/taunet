"""A5 Filing-gate checklist.

Every program alert is accompanied by this checklist. It is a decision aid for
a human (or review agent); Taunet never auto-files. The gate describes
the checks a researcher must satisfy before writing or submitting a report.
"""

GATE_ITEMS = [
    {
        "order": 1,
        "id": "in-scope",
        "label": "Target value appears verbatim in current scope list (re-fetch today).",
    },
    {
        "order": 2,
        "id": "not-intended",
        "label": "Policy/known-issues/docs do NOT describe the behaviour as intended.",
    },
    {
        "order": 3,
        "id": "no-privileged-role",
        "label": "Exploit path needs no privileged role (admin/owner/governance/oracle setter). If it does: STOP, out of scope for filing.",
    },
    {
        "order": 4,
        "id": "unit-check",
        "label": "UNIT CHECK: for any arithmetic claim, assert the unit identity across >=10 real samples (e.g. notional/price == size) BEFORE writing a PoC.",
    },
    {
        "order": 5,
        "id": "duplicate-check",
        "label": "Duplicate check: search program's past disclosures + public PoC repos.",
    },
]


def gate_checklist(program_id: int) -> dict:
    """Return the gate checklist, plus any known data about the program."""
    from .db import connection

    with connection() as conn:
        row = conn.execute(
            "SELECT id,name,policy_url,scope_type FROM programs WHERE id=?", (program_id,)
        ).fetchone()
    return {
        "program_id": program_id,
        "program": dict(row) if row else None,
        "gate": GATE_ITEMS,
        "verdict": "MUST PASS ALL CHECKS BEFORE HUNT OR FILING",
    }


def render_gate(program_id: int) -> str:
    data = gate_checklist(program_id)
    prog = data["program"]
    header = (prog["name"] if prog else f"program#{program_id}")
    lines = [f"GATE CHECK: {header}", "Tick every box before writing a PoC or filing:"]
    for item in data["gate"]:
        lines.append(f"[ ] {item['label']}")
    lines.append("")
    lines.append(data["verdict"])
    return "\n".join(lines)