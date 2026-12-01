"""A4/MCP server (Streamable HTTP) exposing Taunet to an agent fleet.

Exposes read-only tools:
    list_new_programs(since), get_program(id), scope_changes(id),
    top_targets(n), gate_checklist(id)

Implements a minimal Streamable HTTP JSON-RPC 2.0 endpoint (sans SSE fallback)
so agent clients can discover and call tools. Run with `taunet serve-mcp`.
"""

import json
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

from ..config import Config
from .db import connection, get_state, set_state
from .gate import gate_checklist
from .rank import top_targets

UTC = timezone.utc


TOOLS = [
    {
        "name": "list_new_programs",
        "description": (
            "List programs added since a number of days ago or since an ISO timestamp cursor. "
            "Omit both to resume from where the last call left off (mcp:last_cursor state)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "since": {"type": "integer", "description": "Days back (default 7)."},
                "since_cursor": {"type": "string", "description": "ISO timestamp lower bound (overrides since)."},
            },
        },
    },
    {
        "name": "get_program",
        "description": "Fetch one program by id.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "integer"}},
            "required": ["id"],
        },
    },
    {
        "name": "scope_changes",
        "description": "Scope changes for a program id.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "integer"}},
            "required": ["id"],
        },
    },
    {
        "name": "top_targets",
        "description": "Top N programs by score.",
        "inputSchema": {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
        },
    },
    {
        "name": "recent_news",
        "description": "Recent security-news headlines (reading only, not targets).",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
        },
    },
    {
        "name": "gate_checklist",
        "description": "A5 filing-gate checklist for a program id.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "integer"}},
            "required": ["id"],
        },
    },
]



def _call_tool(cfg: Config, name: str, args: dict):
    if name == "list_new_programs":
        # I7: accept since_cursor (ISO timestamp) or since (days).
        # If neither is provided, resume from mcp:last_cursor.
        since_cursor = args.get("since_cursor")
        if since_cursor:
            since_iso = since_cursor
        elif "since" in args:
            since = int(args["since"])
            # B11 fix: use UTC for the cutoff.
            since_iso = (datetime.now(UTC) - timedelta(days=since)).isoformat()
        else:
            # I7: auto-resume from last cursor stored in state.
            since_iso = get_state("mcp:last_cursor") or (
                datetime.now(UTC) - timedelta(days=7)
            ).isoformat()

        with connection() as conn:
            rows = conn.execute(
                "SELECT id, name, platform, reward_max, reward_currency, "
                "reward_class, verification, payment_reachability, launch_date, "
                "first_indexed_at, added_at, policy_url FROM programs "
                "WHERE added_at >= ? ORDER BY added_at",
                (since_iso,),
            ).fetchall()
        result = [dict(r) for r in rows]

        # I7: persist next_cursor for automatic resume on next call.
        if result:
            next_cursor = result[-1]["added_at"]
            set_state("mcp:last_cursor", next_cursor)
        else:
            next_cursor = since_iso

        return {"programs": result, "next_cursor": next_cursor, "count": len(result)}

    if name == "get_program":
        with connection() as conn:
            row = conn.execute("SELECT * FROM programs WHERE id=?", (args["id"],)).fetchone()
        return dict(row) if row else None
    if name == "scope_changes":
        with connection() as conn:
            rows = conn.execute(
                "SELECT sc.change_type, sc.detected_at, sc.evidence_url, sc.keyword_hits, "
                "s.kind, s.value FROM scope_changes sc "
                "JOIN scopes s ON s.id=sc.scope_id WHERE s.program_id=? ORDER BY sc.detected_at",
                (args["id"],),
            ).fetchall()
        return [dict(r) for r in rows]
    if name == "top_targets":
        return top_targets(cfg.profile_tags, limit=args.get("n", 10))
    if name == "recent_news":
        limit = max(1, min(int(args.get("limit", 10)), 50))
        with connection() as conn:
            rows = conn.execute(
                "SELECT title, url, source, published, found_at FROM security_news "
                "ORDER BY found_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
    if name == "gate_checklist":
        return gate_checklist(args["id"])
    raise ValueError(f"unknown tool: {name}")



class McpHandler(BaseHTTPRequestHandler):
    cfg: Config | None = None
    server_version = "Taunet/1.0"

    def _send(self, code: int, body: bytes, content_type: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/mcp" or parsed.path.endswith(("/sse", "/message")):
            # Streamable HTTP: GET may return tool schema; return schema here.
            payload = json.dumps({"protocolVersion": "2025-03-26", "tools": TOOLS}).encode()
            self._send(200, payload)
            return
        self._send(404, b'{"error":"not found"}')

    MAX_BODY = 64 * 1024  # 64 KiB cap on any JSON-RPC body.

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            self._send(400, b'{"error":"bad content-length"}')
            return
        if length < 0 or length > self.MAX_BODY:
            self._send(413, b'{"error":"body too large"}')
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            req = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            self._send(400, b'{"error":"bad json"}')
            return

        method = req.get("method")
        req_id = req.get("id")
        if method == "initialize":
            self._send(
                200,
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {"tools": {"listChanged": False}},
                            "serverInfo": {"name": "taunet-mcp", "version": "1.0"},
                        },
                    }
                ).encode(),
            )
            return
        if method == "tools/list":
            self._send(200, json.dumps({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}).encode())
            return
        if method == "tools/call":
            params = req.get("params", {})
            name = params.get("name", "")
            args = params.get("arguments", {})
            try:
                result = _call_tool(self.cfg, name, args)
                content = [{"type": "text", "text": json.dumps(result)}]
                resp = {"jsonrpc": "2.0", "id": req_id, "result": {"content": content}}
                self._send(200, json.dumps(resp).encode())
            except Exception as exc:  # fail loud, return error object
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32603, "message": str(exc)},
                }
                self._send(200, json.dumps(resp).encode())
            return
        self._send(400, b'{"error":"unsupported method"}')


def serve_mcp(cfg: Config, host: str = "127.0.0.1", port: int = 8765) -> None:
    McpHandler.cfg = cfg
    server = HTTPServer((host, port), McpHandler)
    print(f"Taunet MCP listening on http://{host}:{port}/mcp")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()