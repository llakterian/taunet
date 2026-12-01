"""Local read-only web dashboard for Taunet.

Standard library only, binds to loopback by default. The page uses the
signature design tokens from Rare UI and EasyUI. No writes, no auth: this is a
viewer for the local SQLite store.
"""

from __future__ import annotations

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .config import load_config
from .core.alert import build_digest
from .core.db import connection
from .core.rank import score_program

STATIC = Path(__file__).resolve().parent / "ui"


def _summary() -> dict:
    with connection() as conn:
        counts = {}
        for table in ("programs", "scopes", "feed_items", "change_feed", "security_news"):
            counts[table] = conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
        counts["verified"] = conn.execute(
            "SELECT COUNT(*) AS n FROM programs WHERE verification='verified'"
        ).fetchone()["n"]
        last = conn.execute(
            "SELECT module, finished_at FROM runs WHERE finished_at IS NOT NULL "
            "ORDER BY finished_at DESC LIMIT 1"
        ).fetchone()
    counts["last_run"] = (last["finished_at"] + " " + last["module"]) if last else "never"
    return counts


_PROGRAM_CACHE: dict = {"at": 0.0, "rows": []}


def _programs(limit: int = 25) -> list[dict]:
    import time

    if _PROGRAM_CACHE["rows"] and time.time() - _PROGRAM_CACHE["at"] < 60:
        return _PROGRAM_CACHE["rows"][:limit]
    cfg = load_config()
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, name, platform, reward_max, reward_currency, verification, "
            "launch_date, added_at, policy_url, tags FROM programs"
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["score"] = score_program(r["id"], cfg.profile_tags)
        out.append(item)
    out.sort(key=lambda x: x["score"], reverse=True)
    _PROGRAM_CACHE["rows"] = out
    _PROGRAM_CACHE["at"] = time.time()
    return out[:limit]


def _changes(limit: int = 30) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT cf.event_type, cf.detected_at, cf.detail, p.name AS program, "
            "p.policy_url FROM change_feed cf "
            "LEFT JOIN programs p ON p.id=cf.program_id "
            "ORDER BY cf.detected_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def _news(limit: int = 15) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT title, url, source, published FROM security_news "
            "ORDER BY found_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


class Handler(BaseHTTPRequestHandler):
    server_version = "TaunetUI/1.0"

    def log_message(self, fmt, *args):
        return

    def _json(self, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _static(self, name: str) -> None:
        path = STATIC / name
        if not path.is_file():
            self.send_error(404)
            return
        body = path.read_bytes()
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        routes = {
            "/api/summary": lambda: self._json(_summary()),
            "/api/programs": lambda: self._json(_programs()),
            "/api/changes": lambda: self._json(_changes()),
            "/api/news": lambda: self._json(_news()),
            "/api/digest": lambda: self._json({"text": build_digest(load_config(), delta=True)}),
        }
        if path in routes:
            routes[path]()
            return
        if path in ("/", ""):
            self._static("index.html")
            return
        if path in ("/app.js", "/style.css"):
            self._static(path.lstrip("/"))
            return
        self.send_error(404)


def export_web(out: Path) -> None:
    """Write a static copy of the dashboard plus a data.json snapshot.

    The resulting folder can be published on GitHub Pages or Cloudflare Pages
    with no backend, no secrets and no database exposure.
    """
    import json

    out.mkdir(parents=True, exist_ok=True)
    for name in ("index.html", "style.css", "app.js", "favicon.svg", "_headers"):
        (out / name).write_bytes((STATIC / name).read_bytes())
    snapshot = {
        "summary": _summary(),
        "programs": _programs(25),
        "changes": _changes(30),
        "news": _news(15),
        "digest": {"text": build_digest(load_config(), delta=True)},
    }
    (out / "data.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"static site written to {out}")


def serve_ui(port: int = 8766, bind: str = "127.0.0.1") -> None:
    server = ThreadingHTTPServer((bind, port), Handler)
    print(f"Taunet UI on http://{bind}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
