"""Source: mantis_mcp, poll the official Mantis MCP server.

Server: https://mantis.inverse.finance/mcp
Pre-auth tools: list_bounties, get_bounty.

This module makes read-only RPC-ish calls over MCP JSON-RPC. It polls for new
bounty ids and scope text, storing new programs and scope entries. It NEVER
talks to a live contract, only to Mantis' public MCP endpoint.
"""

import json
import logging
import urllib.request

from ..config import USER_AGENT
from ..core import transaction
from ..core.registry import SourceDegraded, source
from ..core.state import get_cursor, set_cursor

log = logging.getLogger("taunet.mantis")

MANTIS_URL = "https://mantis.inverse.finance/mcp"
DEFAULT_BASE = "https://mantis.inverse.finance"


def rpc_call(url: str, method: str, params: dict, timeout: float = 20.0) -> dict:
    """One MCP JSON-RPC call. Raises on protocol/non-2xx errors."""
    payload = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    ).encode()
    req = urllib.request.Request(
        url, data=payload, headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        # B15 fix: cap the read to 5 MiB: rpc_call bypasses _http.py's
        # MAX_BODY_BYTES guard, so we enforce it here directly.
        body = resp.read(5 * 1024 * 1024).decode("utf-8", errors="replace")
    return json.loads(body)


def list_bounties(url: str = MANTIS_URL) -> list[dict]:
    result = rpc_call(url, "tools/call", {"name": "list_bounties", "arguments": {}})
    return _text_result(result)


def get_bounty(url: str, bounty_id) -> dict:
    result = rpc_call(url, "tools/call", {"name": "get_bounty", "arguments": {"id": bounty_id}})
    items = _text_result(result)
    if isinstance(items, list) and items:
        try:
            return json.loads(items[0]) if isinstance(items[0], str) else items[0]
        except json.JSONDecodeError:
            return {"id": bounty_id, "raw": items[0]}
    return {"id": bounty_id}


def _text_result(result: dict):
    """Extract text pieces from an MCP tools/call result."""
    content = result.get("result", {}).get("content", result.get("content", []))
    bits = []
    for c in content:
        if isinstance(c, dict) and (text := c.get("text")):
            bits.append(text)
        elif isinstance(c, str):
            bits.append(c)
    if len(bits) == 1:
        try:
            return json.loads(bits[0])
        except json.JSONDecodeError:
            return bits
    return bits


def source_run(cfg):
    url = MANTIS_URL
    bounty_list = list_bounties(url)  # raises SourceDegraded via catch below on transport errors

    # Determine payload shape defensively: list of dicts or text JSON.
    if isinstance(bounty_list, dict):
        bounty_list = bounty_list.get("bounties", bounty_list.get("data", []) or [])
    if not isinstance(bounty_list, list):
        raise SourceDegraded("mantis list_bounties returned unexpected shape")

    seen_ids = set()
    for b in bounty_list:
        if isinstance(b, str):
            try:
                b = json.loads(b)
            except json.JSONDecodeError:
                continue
        if not isinstance(b, dict):
            continue
        bid = b.get("id") or b.get("bounty_id")
        if bid is None:
            continue
        seen_ids.add(str(bid))

    # Dedup against persisted bounty ids (the auto `programs.id` is NOT the
    # mantis bounty id, so we cannot reuse it for dedup).
    known_bids = (get_cursor("mantis", "") or "").split(",")
    known = set(b for b in known_bids if b)

    new = 0
    changed = 0
    with transaction() as conn:
        for bid in sorted(seen_ids, key=lambda x: (len(x), x)):
            if bid in known:
                continue
            detail = get_bounty(url, bid)
            name = detail.get("name") or detail.get("title") or f"mantis-bounty-{bid}"
            policy_url = detail.get("website") or detail.get("url") or None
            reward_max = _reward_parse(detail.get("reward") or detail.get("max_reward"))
            cur = conn.execute(
                "INSERT INTO programs(name, platform, policy_url, reward_max, scope_type, "
                "hunter_count, source) VALUES(?,?,?,?,?,?,?)",
                (name, "mantis", policy_url, reward_max, "smart-contract", None, "mantis"))
            pid = cur.lastrowid
            scope_text = detail.get("scope") or detail.get("scopes") or ""
            for line in _split_scope(scope_text):
                value = line.strip()
                if not value:
                    continue
                conn.execute(
                    "INSERT INTO scopes(program_id, kind, value) VALUES(?,?,?) "
                    "ON CONFLICT(program_id,kind,value) DO NOTHING",
                    (pid, "contract", value))
            changed += 1
            new += 1
            known.add(bid)

    # Persist the full set of seen bounty ids so future runs can dedup.
    full_cursor = ",".join(sorted(known))
    if full_cursor:
        set_cursor("mantis", full_cursor)
    return {"new": new, "changed": changed}


def _split_scope(text) -> list[str]:
    if isinstance(text, list):
        return [str(x) for x in text]
    if isinstance(text, str):
        return [ln for ln in text.replace("\n", ",").split(",") if ln.strip()]
    return []


def _reward_parse(value):
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return int(value)
        text = str(value)
        # "USDC 50,000" style
        import re

        m = re.search(r"(\d[\d,]*)", text)
        if m:
            return int(m.group(1).replace(",", ""))
    except (TypeError, ValueError):
        pass
    return None


@source("mantis_mcp", help="Poll Mantis MCP server for new bounties")
def mantis_mcp(cfg):
    try:
        return source_run(cfg)
    except (urllib.error.URLError, urllib.error.HTTPError) as exc:
        raise SourceDegraded(f"mantis_mcp unreachable: {exc}")
    except SourceDegraded:
        raise


__all__ = ["mantis_mcp", "rpc_call", "list_bounties", "get_bounty"]