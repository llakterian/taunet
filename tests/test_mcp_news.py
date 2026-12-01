"""Tests for the MCP server's read-only tools, incl. the recent_news thread."""

from taunet.core import transaction
from taunet.core.mcp import TOOLS, _call_tool


def test_mcp_tools_list_has_recent_news():
    names = [t["name"] for t in TOOLS]
    assert "recent_news" in names
    assert "top_targets" in names
    assert "list_new_programs" in names


def test_mcp_recent_news_returns_only_reading(db_env):
    from taunet.config import Config

    with transaction() as conn:
        conn.execute(
            "INSERT INTO security_news(title, url, source) "
            "VALUES('Hack hits bank','https://x/1','therecord')"
        )
        conn.execute(
            "INSERT INTO programs(name, platform, source) "
            "VALUES('A Real Bounty','immunefi','platforms')"
        )

    cfg = Config({}, None)
    items = _call_tool(cfg, "recent_news", {"limit": 5})
    titles = [i["title"] for i in items]
    assert "Hack hits bank" in titles
    # The bounty program is NOT in the news thread.
    assert "A Real Bounty" not in titles

    # And list_new_programs is not polluted by headline rows.
    # And list_new_programs is not polluted by headline rows.
    # I7: list_new_programs now returns {"programs": [...], "next_cursor": ..., "count": ...}
    result = _call_tool(cfg, "list_new_programs", {"since": 7})
    progs = result["programs"] if isinstance(result, dict) else result
    assert "A Real Bounty" in [p["name"] for p in progs]
    assert all("Hack hits bank" != p["name"] for p in progs)