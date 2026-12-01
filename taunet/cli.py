"""Taunet CLI.

Commands:
    run [--module M]          run all (or one) source modules
    digest [--send]           print (and optionally send) the morning digest
    programs --new [--since D]
    scopes --changed
    gate <program_id>
    import <file.csv>
    serve-mcp [--port N]
    serve-ui [--port N]
    vacuum
    list-sources
"""

import argparse
import fcntl
import logging
import sys
from pathlib import Path

from .config import Config, load_config
from .core import init_db, connection, transaction, record_alert as alert
from .core.gate import render_gate
from .core.alert import build_digest, mark_sent, send_telegram, stamp_digest_sent
from .core.mcp import serve_mcp


_SOURCES_LOADED = False


def _register_sources():
    """Import the sources package once so @source decorators register."""
    global _SOURCES_LOADED
    if _SOURCES_LOADED:
        return
    from . import sources as _s  # noqa: F401

    _SOURCES_LOADED = True


def cmd_run(cfg, args):
    from .core.registry import run_module, sources

    _register_sources()
    reg = sources()
    if args.module:
        names = [args.module] if args.module in reg else []
        if not names:
            print(f"unknown module: {args.module}", file=sys.stderr)
            return 1
    else:
        names = sorted(reg)

    from .config import db_path

    # A slow source can outlast the 15 minute poll interval. Refuse to start a
    # second run so two processes never fight over SQLite or leave stuck rows.
    lock_path = Path(str(db_path()) + ".lock")
    with lock_path.open("w") as lock_fh:
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another taunet run is in progress, skipping", file=sys.stderr)
            return 0
        total_new = total_changed = 0
        for name in names:
            try:
                counts = run_module(name, cfg)
            except Exception as exc:
                print(f"[{name}] failed: {exc}", file=sys.stderr)
                continue
            total_new += counts.get("new", 0)
            total_changed += counts.get("changed", 0)
            print(f"[{name}] new={counts.get('new',0)} changed={counts.get('changed',0)}")
        alert("RUN_COMPLETE", {"modules": len(names), "new": total_new,
                               "changed": total_changed})
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    # Pre-init the DB so all subcommands have a schema.
    init_db()

    parser = argparse.ArgumentParser(prog="taunet", description="Taunet passive intelligence")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run all source modules")
    p_run.add_argument("--module", default=None, help="run only this module")
    p_run.add_argument("--config", default=None)

    p_digest = sub.add_parser("digest", help="print/build the digest")
    p_digest.add_argument("--send", action="store_true", help="send via Telegram")
    p_digest.add_argument("--since", type=int, default=None, help="days of history")
    p_digest.add_argument("--delta", action="store_true", help="only programs not yet sent in a prior digest")
    p_digest.add_argument("--config", default=None)

    p_prog = sub.add_parser("programs", help="list programs")
    p_prog.add_argument("--new", action="store_true")
    p_prog.add_argument("--since", type=int, default=7)
    p_prog.add_argument("--all", action="store_true", dest="show_all", help="include low-score programs")
    p_prog.add_argument("--config", default=None)


    p_scope = sub.add_parser("scopes", help="list scope changes")
    p_scope.add_argument("--changed", action="store_true")
    p_scope.add_argument("--config", default=None)

    p_gate = sub.add_parser("gate", help="print the filing-gate checklist for a program")
    p_gate.add_argument("program_id", type=int)
    p_gate.add_argument("--poc", default=None, help="file with the PoC text")
    p_gate.add_argument("--known-checked", action="store_true",
                         help="the known issues page has been read")
    p_gate.add_argument("--config", default=None)

    p_import = sub.add_parser("import", help="import programs from CSV")
    p_import.add_argument("file", help="path to programs.csv")
    p_import.add_argument("--config", default=None)

    p_mcp = sub.add_parser("serve-mcp", help="run the MCP server")
    p_mcp.add_argument("--port", type=int, default=8765)
    p_mcp.add_argument("--config", default=None)

    sub.add_parser("classify", help="set reward class and payment reachability "
                                    "for every program that has none")

    p_ui = sub.add_parser("serve-ui", help="local read-only web dashboard")
    p_ui.add_argument("--port", type=int, default=8766)
    p_ui.add_argument("--config", default=None)

    p_export = sub.add_parser("export-web", help="write a static site with data.json")
    p_export.add_argument("--out", default="site", help="output directory")
    p_export.add_argument("--config", default=None)

    sub.add_parser("vacuum", help="VACUUM the database")
    sub.add_parser("list-sources", help="list registered source modules")

    args = parser.parse_args(argv)
    cfg = load_config(args.__dict__.get("config"))

    if args.command == "list-sources":
        from .core.registry import sources

        _register_sources()
        for name, s in sorted(sources().items()):
            print(f"{name}\t{s.help}")
        return 0
    if args.command == "vacuum":
        with connection() as conn:
            conn.execute("VACUUM")
        print("vacuumed")
        return 0
    if args.command == "run":
        return cmd_run(cfg, args)
    if args.command == "digest":
        delta = args.delta if hasattr(args, "delta") else False
        text = build_digest(cfg, since_days=args.since, delta=delta)
        print(text, end="")
        if args.send:
            if send_telegram(cfg, text):
                mark_sent(type_="SOURCE_DEGRADED")
                # I2: stamp programs as sent for delta mode.
                _stamp_sent_programs(cfg, args.since)
                print("[sent via Telegram]")
            else:
                print("[send failed]", file=sys.stderr)
                return 1
        return 0

    if args.command == "programs":
        return cmd_programs(cfg, args)
    if args.command == "scopes":
        return cmd_scopes(cfg, args)
    if args.command == "gate":
        poc = ""
        poc_file = getattr(args, "poc", None)
        if poc_file:
            try:
                poc = Path(poc_file).read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                print(f"could not read PoC file: {exc}", file=sys.stderr)
                return 1
        print(render_gate(args.program_id, poc, getattr(args, "known_checked", False)))
        return 0
    if args.command == "import":
        return cmd_import(cfg, args)
    if args.command == "serve-mcp":
        serve_mcp(cfg, port=args.port)
        return 0
    if args.command == "serve-ui":
        from .ui import serve_ui
        serve_ui(port=args.port)
        return 0
    if args.command == "export-web":
        from .ui import export_web
        export_web(Path(args.out))
        return 0
    if args.command == "classify":
        from .core.classify import reachability, reward_class
        from .config import load_researcher
        researcher = load_researcher()
        from .core.db import connection as read_conn, transaction
        with read_conn() as conn:
            rows = conn.execute(
                "SELECT id, reward_max, reward_currency, verification, platform, "
                "kyc_required FROM programs WHERE reward_class IS NULL "
                "OR reward_class='' OR reward_class='UNKNOWN' "
                "OR payment_reachability IS NULL OR payment_reachability='' "
                "OR payment_reachability='UNKNOWN'"
            ).fetchall()
        updated = 0
        with transaction() as conn:
            for row in rows:
                keys = row.keys()
                cls = reward_class(row["reward_max"], row["verification"])
                reach = reachability(row["reward_currency"], row["platform"],
                                     row["kyc_required"], researcher,
                                     row["reward_max"])
                conn.execute(
                    "UPDATE programs SET reward_class=?, payment_reachability=? "
                    "WHERE id=?",
                    (cls, reach, row["id"]),
                )
                updated += 1
        print(f"classified {updated} programs")
        return 0
    return 0


def cmd_programs(cfg, args):
    from datetime import datetime, timedelta, timezone

    UTC = timezone.utc
    # B11 fix: use UTC so comparison to SQLite datetime('now') is accurate.
    since_iso = (
        (datetime.now(UTC) - timedelta(days=args.since)).isoformat()
        if not args.new
        else "1970-01-01"
    )
    q = (
        "SELECT id, name, platform, reward_max, added_at, source, scope_shrinking "
        "FROM programs"
    )
    params: tuple = ()
    if not (args.show_all or args.new):
        q += " WHERE added_at >= ?"
        params = (since_iso,)
    q += " ORDER BY added_at DESC"
    with connection() as conn:
        rows = conn.execute(q, params).fetchall()
    for r in rows:
        shrink = " ⚠SHRINKING" if r["scope_shrinking"] else ""
        print(
            f"{r['id']}\t{r['name']}\t{r['platform'] or ''}\t"
            f"max {r['reward_max'] or ''}\t{r['added_at']}{shrink}"
        )
    return 0



def cmd_scopes(cfg, args):
    with connection() as conn:
        rows = conn.execute(
            "SELECT sc.id, sc.change_type, sc.detected_at, sc.evidence_url, p.name "
            "FROM scope_changes sc JOIN scopes s ON s.id=sc.scope_id "
            "JOIN programs p ON p.id=s.program_id ORDER BY sc.detected_at DESC"
        ).fetchall()
    for r in rows:
        print(
            f"{r['id']}\t[{r['change_type']}]\t{r['name']}\t{r['detected_at']}\t"
            f"{r['evidence_url'] or ''}"
        )
    return 0


def cmd_import(cfg, args):
    import csv

    path = Path(args.file)
    if not path.exists():
        print(f"no such file: {path}", file=sys.stderr)
        return 1
    new = updated = 0
    with transaction() as conn:
        with open(path, newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                name = row.get("name") or row.get("Name")
                if not name:
                    continue
                platform = row.get("platform") or row.get("Platform") or "manual"
                policy_url = row.get("policy_url") or row.get("policy")
                reward_max = _int(row.get("max_payout")) or _int(row.get("reward_max"))
                hunter_count = _int(row.get("hunter_count"))
                scope_type = row.get("scope_type") or "unknown"
                # B13 fix: dedup by name only, not (name, platform), so an
                # existing program from bounty_index is not duplicated by a
                # CSV import with a different platform.
                existing = conn.execute(
                    "SELECT id FROM programs WHERE name=?", (name,)
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE programs SET policy_url=COALESCE(?,policy_url), "
                        "reward_max=COALESCE(?,reward_max), hunter_count=COALESCE(?,hunter_count) "
                        "WHERE id=?",
                        (policy_url, reward_max, hunter_count, existing["id"]),
                    )
                    updated += 1
                else:
                    conn.execute(
                        "INSERT INTO programs(name, platform, policy_url, reward_max, hunter_count, "
                        "scope_type, source) VALUES(?,?,?,?,?,?,?)",
                        (name, platform, policy_url, reward_max, hunter_count, scope_type, "manual"),
                    )
                    new += 1
    print(f"imported: {new} new, {updated} updated")
    return 0


def _stamp_sent_programs(cfg, since_days):
    """I2: after a successful digest send, stamp all surfaced programs."""
    from datetime import datetime, timedelta, timezone
    from .core.rank import score_program

    UTC = timezone.utc
    since = since_days or cfg.digest_since_days
    since_iso = (datetime.now(UTC) - timedelta(days=since)).isoformat()
    with connection() as conn:
        rows = conn.execute(
            "SELECT id FROM programs WHERE added_at >= ? AND digest_sent_at IS NULL",
            (since_iso,),
        ).fetchall()
    ids = [
        r["id"] for r in rows
        if score_program(r["id"], cfg.profile_tags) >= cfg.digest_min_score
    ]
    stamp_digest_sent(ids)



def _int(v):
    try:
        return int(str(v).replace(",", ""))
    except (TypeError, ValueError, AttributeError):
        return None


if __name__ == "__main__":
    raise SystemExit(main())