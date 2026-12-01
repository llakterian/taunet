"""Registry that decorator-registered source modules use.

A Source is a callable with metadata. Each source module (<name>.py under
taunet/sources) calls the :func:`source` decorator once, pointing to its run
function. The CLI discovers and runs modules by name.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from .db import get_state, record_alert, set_state, transaction

log = logging.getLogger("taunet")

# Quarantine state key prefix. Stored as ISO timestamp = expiry time.
_QUARANTINE_PREFIX = "quarantine:"
_QUARANTINE_HOURS = 24


class SourceDegraded(RuntimeError):
    """A feed changed its layout/format and can no longer be parsed.

    It must be raised (not swallowed) so an ALERT/SOURCE_DEGRADED is emitted;
    it never crashes the whole run and never silently returns empty.
    """


@dataclass
class Source:
    name: str
    run: Callable
    help: str = ""

    def __post_init__(self):
        if not callable(self.run):
            raise TypeError(f"source {self.name}: run must be callable")


_REGISTRY: dict[str, Source] = {}


def source(name: str, help: str = ""):
    """Decorator registering a run function as a scheduled source module."""

    def _decorator(fn: Callable) -> Callable:
        if name in _REGISTRY:
            raise ValueError(f"duplicate source module registered: {name}")
        _REGISTRY[name] = Source(name=name, run=fn, help=help)
        return fn

    return _decorator


def sources() -> dict[str, Source]:
    return dict(_REGISTRY)


def _quarantine_key(name: str) -> str:
    return f"{_QUARANTINE_PREFIX}{name}"


def _is_quarantined(name: str) -> bool:
    """Return True if the module is in quarantine and the expiry has not passed."""
    val = get_state(_quarantine_key(name))
    if not val:
        return False
    try:
        expiry = datetime.fromisoformat(val)
        if expiry > datetime.now(timezone.utc):
            log.warning("Module %s is quarantined until %s, skipping", name, expiry.isoformat())
            return True
        # Quarantine expired; clear it.
        set_state(_quarantine_key(name), "")
    except ValueError:
        pass
    return False


def _maybe_quarantine(name: str, cfg) -> None:
    """Quarantine a module if it has hit SOURCE_DEGRADED too many times.

    I8 fix: counts consecutive SOURCE_DEGRADED alerts for the module and sets
    an expiry timestamp so subsequent runs skip it for QUARANTINE_HOURS.
    """
    threshold = getattr(cfg, "quarantine_runs", 3)
    with __import__("sqlite3").connect(__import__("os").getenv("TAUNET_DB") or
                                       __import__("taunet.config", fromlist=["DEFAULT_DB"]).DEFAULT_DB
                                       ) as conn:
        conn.row_factory = __import__("sqlite3").Row
        # Count how many SOURCE_DEGRADED alerts for this module exist without a
        # successful run in between.
        # An unsent degradation has sent_at=NULL. Counting only sent alerts
        # meant the threshold could never trip. Count unsent ones too.
        recent_degraded = conn.execute(
            "SELECT COUNT(*) AS n FROM alerts "
            "WHERE type='SOURCE_DEGRADED' "
            "AND json_extract(payload_json, '$.module') = ? "
            "AND (sent_at IS NULL OR sent_at >= COALESCE("
            "  (SELECT MAX(finished_at) FROM runs WHERE module=? AND status='ok'),"
            "  '2000-01-01'"
            "))",
            (name, name),
        ).fetchone()["n"]
    if recent_degraded >= threshold:
        expiry = (datetime.now(timezone.utc) + timedelta(hours=_QUARANTINE_HOURS)).isoformat()
        set_state(_quarantine_key(name), expiry)
        log.warning(
            "Module %s quarantined for %d hours after %d consecutive SOURCE_DEGRADED alerts",
            name, _QUARANTINE_HOURS, recent_degraded,
        )


def run_module(name: str, cfg) -> dict:
    """Run one source module inside a run record.

    B2 fix: the runs row is updated in a `finally` block so it is always
    written, even when an unexpected exception is re-raised.

    I8 fix: checks and applies quarantine before running.

    Fail-loud: a SourceDegraded raises an alert but does not crash the run;
    any other exception is recorded as a failed run and re-raised so the CLI
    can surface it. Returns summary counts.
    """
    reg = _REGISTRY.get(name)
    if reg is None:
        raise KeyError(f"unknown source module: {name}")

    # I8: quarantine check.
    if _is_quarantined(name):
        return {"new": 0, "changed": 0, "note": "quarantined"}

    from ..config import db_path

    with transaction(db_path()) as conn:
        conn.execute(
            "INSERT INTO runs(module, started_at, status) VALUES(?, datetime('now'), 'running')",
            (name,),
        )
        run_id = conn.execute("SELECT last_insert_rowid() AS r").fetchone()["r"]

    status = "failed"
    counts: dict = {}
    exc_to_reraise = None

    try:
        counts = reg.run(cfg) or {}
        status = "ok"
    except SourceDegraded as exc:
        record_alert("SOURCE_DEGRADED", {"module": name, "detail": str(exc)}, channel="digest")
        status = "degraded"
        counts = {}
        log.warning("SourceDegraded in %s: %s", name, exc)
        # I8: check if we should quarantine after this degradation.
        try:
            _maybe_quarantine(name, cfg)
        except Exception:
            log.debug("quarantine check failed for %s", name, exc_info=True)
    except Exception as exc:
        status = "failed"
        counts = {}
        log.exception("Source %s failed", name)
        exc_to_reraise = exc
    finally:
        # B2 fix: always update the runs row, even on unexpected exceptions.
        try:
            with transaction(db_path()) as conn:
                conn.execute(
                    "UPDATE runs SET finished_at=datetime('now'), status=?, "
                    "new_items=?, changed_items=? WHERE id=?",
                    (status, counts.get("new", 0), counts.get("changed", 0), run_id),
                )
        except Exception:
            log.exception("Failed to update run record %d for %s", run_id, name)

    if exc_to_reraise is not None:
        raise exc_to_reraise

    return counts