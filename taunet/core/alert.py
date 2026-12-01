"""A6 Alerting, digest text builder + Telegram send.

The digest is markdown/plain text in the documented format:
    TAUNET <date> | <n> new programs, <n> scope changes
    .

Changes:
  B11: _since() and _days_since() now use datetime.now(timezone.utc) so the
       comparison with SQLite's datetime('now') (UTC) is consistent on any host.
  I2:  build_digest supports --delta mode (only programs not yet sent in a
       prior digest) and stamps digest_sent_at after sending.
  I3:  scope-shrinking programs get a ⚠ marker in the digest.
  I9:  programs split into JUST IN (<24 h) and THIS WEEK (1-7 d) buckets;
       programs below cfg.digest_min_score are suppressed (count shown).
"""

import html as html_lib
import re
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone

from ..config import Config
from .db import connection, transaction

UTC = timezone.utc
DIGEST_LIMIT = 10


def _since(days: int) -> str:
    # B11 fix: use UTC so comparison to SQLite datetime('now') is accurate.
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def build_digest(cfg: Config, since_days: int | None = None, delta: bool | None = None) -> str:
    """Build the plain-text digest of new programs and scope changes.

    Parameters
    ----------
    since_days : int | None
        Override the window from config.
    delta : bool | None
        If True (or cfg.digest_delta), only include programs whose
        digest_sent_at is NULL (I2).
    """
    since = since_days or cfg.digest_since_days
    since_iso = _since(since)
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    use_delta = delta if delta is not None else cfg.digest_delta
    min_score = cfg.digest_min_score

    with connection() as conn:
        base_q = "SELECT * FROM programs WHERE added_at >= ?"
        if use_delta:
            base_q += " AND digest_sent_at IS NULL"
        base_q += " ORDER BY added_at"
        new_programs = conn.execute(base_q, (since_iso,)).fetchall()

        scope_changes = conn.execute(
            "SELECT sc.id, sc.change_type, sc.detected_at, sc.evidence_url, "
            "       p.name AS program "
            "FROM scope_changes sc JOIN scopes s ON s.id=sc.scope_id "
            "JOIN programs p ON p.id=s.program_id "
            "WHERE sc.detected_at >= ? ORDER BY sc.detected_at",
            (since_iso,)).fetchall()
        secrets = conn.execute(
            "SELECT * FROM secret_hits WHERE status='UNREVIEWED' "
            "AND found_at >= ? ORDER BY found_at",
            (since_iso,)).fetchall()
        news_items = conn.execute(
            "SELECT title, url, source, published FROM security_news "
            "WHERE found_at >= ? ORDER BY found_at DESC LIMIT ?",
            (since_iso, 8)).fetchall()

    header = (
        f"TAUNET {today} | programs new in last {since}d: {len(new_programs)}, "
        f"scope changes in last {since}d: {len(scope_changes)}"
    )
    lines = [header, ""]

    if new_programs:
        from .rank import score_program, top_targets

        ranked = {t["id"]: t for t in top_targets(cfg.profile_tags, 50)}

        # A $0 target never shares a heading with a paying target, and an unclassified
# row never sits under a paying heading either.
        paid: list[str] = []
        vdp: list[str] = []
        unknown: list[str] = []
        suppressed = 0
        for p in new_programs:
            sc = ranked.get(p["id"], {})
            prog_score = sc.get("score", score_program(p["id"], cfg.profile_tags))
            if prog_score < min_score:
                suppressed += 1
                continue
            age_h = _hours_since(p["added_at"])
            keys = p.keys()
            cls = p["reward_class"] if "reward_class" in keys else "UNKNOWN"

            shrinking = p["scope_shrinking"] if "scope_shrinking" in keys else False
            indexed = _days_since(
                (p["first_indexed_at"] if "first_indexed_at" in keys and
                 p["first_indexed_at"] else p["added_at"])
            )
            score_txt = f"score {prog_score}" if prog_score else ""
            shrink_txt = "  scope shrinking" if shrinking else ""
            if "verification" in keys and p["verification"] == "unverified":
                ver_txt = " [UNVERIFIED]"
            elif "verification" in keys and p["verification"] == "enriched":
                ver_txt = " [POLICY PAGE READ]"
            else:
                ver_txt = ""
            reward_txt = ("reward unknown" if not p["reward_max"]
                         else f"max ${p['reward_max']:,}")
            badge = {"PAID": "[PAID]", "VDP": "[VDP]", "UNKNOWN": "[CLASS UNKNOWN]"}[cls]
            reach = p["payment_reachability"] if "payment_reachability" in keys else "UNKNOWN"
            reach_txt = "" if reach in ("", "UNKNOWN") else f" [{reach}]"
            line = (
                f"- {p['name']}, {p['platform'] or '?'}, indexed {indexed}d ago, "
                f"{reward_txt} {score_txt} {badge}{reach_txt}{shrink_txt}{ver_txt}"
            )
            if p["policy_url"]:
                line += f"\n  policy: {p['policy_url']} | gate: {_gate_url(p['id'])}"
            if age_h < 24:
                line = "NEW IN LAST 24H " + line
            if cls == "VDP":
                vdp.append(line)
            elif cls == "PAID":
                paid.append(line)
            else:
                unknown.append(line)

        sections = (
            (f"PAID, NEW IN LAST {since}d (top {DIGEST_LIMIT})", paid),
            ("VDP, DISCLOSURE ONLY, NEW IN LAST %dd (no reward)" % since, vdp),
            (f"CLASS UNKNOWN, NEW IN LAST {since}d (reward not confirmed)", unknown),
        )
        for title, rows in sections:
            if rows:
                lines.append(title)
                lines.extend(rows[:DIGEST_LIMIT])
                lines.append("")
        if suppressed:
            lines.append(
                f"(+{suppressed} programs below score threshold {min_score:.2f}, "
                "run 'programs --all' to see)"
            )
            lines.append("")

    if scope_changes:
        lines.append(f"SCOPE CHANGES ({len(scope_changes)})")
        for sc in scope_changes[:DIGEST_LIMIT]:
            d = sc["detected_at"][:10]
            lines.append(
                f"- [{sc['change_type'].upper()}] {sc['program']}, {d}"
                + (f"  evidence: {sc['evidence_url']}" if sc["evidence_url"] else "")
            )
        lines.append("")

    if secrets:
        lines.append("SECRET HIT (unreviewed):")
        for s in secrets[:5]:
            lines.append(f"- {s['repo']} {s['path']} {s['rule']}: DO NOT USE, review manually.")
        lines.append("")

    if news_items:
        lines.append("SECURITY NEWS (reading, not targets):")
        for it in news_items:
            lines.append(
                f"- {it['title']}"
                + (f"  {it['url']}" if it["url"] else "")
            )
        lines.append("")

    with connection() as conn:
        changes = conn.execute(
            "SELECT cf.event_type, cf.detail, p.name AS program, cf.detected_at "
            "FROM change_feed cf LEFT JOIN programs p ON p.id=cf.program_id "
            "WHERE cf.detected_at >= ? ORDER BY cf.detected_at DESC LIMIT ?",
            (since_iso, DIGEST_LIMIT),
        ).fetchall()
    if changes:
        lines.append(f"CHANGE FEED ({len(changes)}, last {since}d)")
        for c in changes:
            lines.append(
                f"- [{c['event_type']}] {c['program'] or 'unmatched'}, "
                f"{c['detected_at'][:10]}: {(c['detail'] or '')[:160]}"
            )
        lines.append("")

    with connection() as conn:
        clauses = conn.execute(
            "SELECT pv.program_id, pv.url, pv.changed_terms, pv.fetched_at, "
            "       p.name AS program FROM policy_versions pv "
            "JOIN programs p ON p.id=pv.program_id "
            "WHERE pv.changed_terms IS NOT NULL AND pv.fetched_at >= ? "
            "ORDER BY pv.fetched_at DESC LIMIT ?",
            (since_iso, DIGEST_LIMIT),
        ).fetchall()
    if clauses:
        lines.append("POLICY CLAUSE CHANGES (read before filing):")
        for c in clauses:
            lines.append(
                f"- {c['program']}, clause changed: {c['changed_terms']}, "
                f"{c['fetched_at'][:10]}, {c['url']}"
            )
        lines.append("")

    degraded = _recent_source_alerts(since_iso)
    if degraded:
        lines.append("SOURCE DEGRADED:")
        for d in degraded:
            lines.append(f"- {d['payload_json']}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def stamp_digest_sent(program_ids: list[int]) -> None:
    """I2: mark programs as sent in this digest so delta mode skips them next time."""
    if not program_ids:
        return
    from .db import db_path
    with transaction(db_path()) as conn:
        for pid in program_ids:
            conn.execute(
                "UPDATE programs SET digest_sent_at=datetime('now') WHERE id=?", (pid,)
            )


def _days_since(iso: str) -> int:
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0, int((datetime.now(UTC) - dt).total_seconds() // 86400))
    except (ValueError, TypeError):
        return 0


def _hours_since(iso: str) -> float:
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, (datetime.now(UTC) - dt).total_seconds() / 3600.0)
    except (ValueError, TypeError):
        return 999.0


def _gate_url(program_id: int) -> str:
    # The digest already prefixes the line with "gate:", so keep the bare id.
    return f"{program_id}"


def _recent_source_alerts(since_iso: str) -> list:
    """Unsent degradations inside the digest window.

    Alerts now carry created_at, so a degradation from last week no longer
    appears in every digest until something happens to clear it.
    """
    with connection() as conn:
        rows = conn.execute(
            "SELECT payload_json FROM alerts "
            "WHERE type='SOURCE_DEGRADED' AND sent_at IS NULL "
            "AND created_at >= ? ORDER BY created_at",
            (since_iso,),
        ).fetchall()
    return list(rows)


URL_RE = re.compile(r"https?://[^\s<>]+")


def _telegram_html(text: str) -> str:
    """Escape the digest and turn bare URLs into explicit HTML links."""
    escaped = html_lib.escape(text)
    return URL_RE.sub(lambda m: f'<a href="{m.group(0)}">{m.group(0)}</a>', escaped)


def send_telegram(cfg: Config, text: str) -> bool:
    """Send the digest to Telegram via sendMessage. Returns True on success."""
    token = cfg.telegram_bot_token
    chat_id = cfg.telegram_chat_id
    if not token or not chat_id:
        raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set")

    import urllib.request

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    # HTML, not Markdown. Digest lines contain brackets that Telegram's strict
    # Markdown parser rejects with HTTP 400. HTML mode also gives explicit
    # clickable links, which plain text does not reliably auto-link. Split long
    # digests under the 4096 character message limit.
    chunks = [text[i:i + 3600] for i in range(0, len(text), 3600)] or [""]
    try:
        for chunk in chunks:
            data = urllib.parse.urlencode(
                {"chat_id": chat_id, "text": _telegram_html(chunk), "parse_mode": "HTML"}
            ).encode()
            req = urllib.request.Request(url, data=data, method="POST")
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status != 200:
                    return False
        return True
    except urllib.error.HTTPError as exc:
        # Do NOT let the failing URL (which contains the bot token) reach logs.
        raise RuntimeError(f"telegram send failed (HTTP {exc.code})") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"telegram unreachable: {exc.reason}") from None


def mark_sent(type_: str | None = None, channel: str | None = "digest") -> int:
    """Mark delivered rows as sent so the same item is never alerted twice."""
    from .db import db_path

    with transaction(db_path()) as conn:
        if type_:
            cur = conn.execute(
                "UPDATE alerts SET sent_at=datetime('now') WHERE sent_at IS NULL AND type=?",
                (type_,))
        elif channel:
            cur = conn.execute(
                "UPDATE alerts SET sent_at=datetime('now') WHERE sent_at IS NULL AND channel=?",
                (channel,))
        else:
            cur = conn.execute(
                "UPDATE alerts SET sent_at=datetime('now') WHERE sent_at IS NULL"
            )
    return cur.rowcount