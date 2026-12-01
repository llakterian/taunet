"""State cursors per module, stored in SQLite state table.

Each source module keeps its own cursor (last seen id / timestamp / position)
so a run picks up where the previous one left off.
"""

from .db import get_state, set_state

__all__ = ["get_cursor", "set_cursor"]


def get_cursor(module: str, default: str | None = None) -> str | None:
    """Return the stored cursor for a module, or default."""
    return get_state(f"cursor:{module}", default)


def set_cursor(module: str, value: str) -> None:
    """Persist the cursor for a module."""
    set_state(f"cursor:{module}", value)