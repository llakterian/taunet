"""Source: deploys, watch deployer addresses for new contract creations.

For each deployer watchlist address, we query a public block-explorer API
(Blockscout, or Etherscan with a key) for contract-creation transactions and
emit new contracts tagged FUTURE_SCOPE. PASSIVE read of public explorer API
only; never a live RPC write.
"""

import json
import logging
import re
import urllib.error
import urllib.parse

from ..core import transaction
from ..core.registry import SourceDegraded, source
from ._http import RetryingRateLimited

log = logging.getLogger("taunet.deploys")


def blockscout_creator_txs(client, network_base: str, address: str) -> list[dict]:
    """Recent contract-creation txs for `address` via Blockscout public API."""
    url = f"{network_base}/api/v2/addresses/{address}/transactions"
    params = {"filter": "to_null", "transaction_type": "contract_creation"}
    url = url + "?" + urllib.parse.urlencode(params)
    _, body = client.get_text(url)
    data = json.loads(body)
    items = data.get("items", [])
    out = []
    for tx in items:
        out.append(
            {
                "hash": tx.get("hash"),
                "created_contract": tx.get("created_contract", {}).get("hash")
                if isinstance(tx.get("created_contract"), dict) else tx.get("created_contract"),
                "timestamp": tx.get("timestamp"),
            }
        )
    return out


def _is_checksummed_hex(s: str) -> bool:
    return bool(re.fullmatch(r"0x[a-fA-F0-9]{40}", s))


def source_run(cfg):
    addresses = cfg.deployer_addresses
    networks = cfg.blockscout_networks
    if not addresses or not networks:
        return {"new": 0, "changed": 0, "note": "deployer watchlist empty"}

    client = RetryingRateLimited(requests_per_min=5)
    new = 0
    with transaction() as conn:
        for address in addresses:
            if not _is_checksummed_hex(address):
                continue
            for net in networks:
                try:
                    txs = blockscout_creator_txs(client, net.rstrip("/"), address)
                except (urllib.error.URLError, urllib.error.HTTPError) as exc:
                    raise SourceDegraded(f"deploys: {net} unreachable ({exc})") from exc
                for tx in txs:
                    contract = tx.get("created_contract")
                    if not contract:
                        continue
                    contract = contract.lower()
                    existing = conn.execute(
                        "SELECT id FROM scopes WHERE value=?", (contract,)
                    ).fetchone()
                    if existing:
                        continue
                    cur = conn.execute(
                        "INSERT INTO scopes(program_id, kind, value) VALUES(?,?,?)",
                        (_futurescope_program_id(conn), "contract", contract))
                    conn.execute(
                        "INSERT INTO scope_changes(scope_id, change_type, detected_at, "
                        "evidence_url) VALUES(?, 'new', datetime('now'), ?)",
                        (cur.lastrowid,
                         f"{net}/tx/{tx['hash']}" if tx.get("hash") else None))
                    new += 1
    return {"new": new, "changed": 0}


def _futurescope_program_id(conn):
    row = conn.execute(
        "SELECT id FROM programs WHERE name='FUTURE_SCOPE' AND source='deploys'"
    ).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO programs(name, platform, scope_type, source) VALUES('FUTURE_SCOPE','deploys','contract','deploys')"
    )
    return cur.lastrowid


@source("deploys", help="Watch deployer addresses for new contract creations (FUTURE_SCOPE)")
def deploys(cfg):
    return source_run(cfg)


__all__ = ["deploys", "blockscout_creator_txs"]