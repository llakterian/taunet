"""Legacy-DB migration check: old news rows move out of programs."""
import os
import sqlite3


def test_legacy_migration_moves_news_out(tmp_path, monkeypatch):
    DB = str(tmp_path / "legacy.db")
    c = sqlite3.connect(DB)
    c.executescript(
        """
        CREATE TABLE programs(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT,
            platform TEXT,policy_url TEXT,reward_min INTEGER,reward_max INTEGER,
            scope_type TEXT,hunter_count INTEGER,
            added_at TEXT DEFAULT (datetime('now')),source TEXT);
        CREATE TABLE scopes(id INTEGER PRIMARY KEY AUTOINCREMENT,program_id INTEGER,
            kind TEXT,value TEXT,first_seen TEXT,last_seen TEXT);
        CREATE TABLE scope_changes(id INTEGER PRIMARY KEY AUTOINCREMENT,scope_id INTEGER,
            change_type TEXT,detected_at TEXT,evidence_url TEXT,keyword_hits TEXT);
        CREATE TABLE policies(id INTEGER PRIMARY KEY AUTOINCREMENT,program_id INTEGER,
            raw_text TEXT,known_issues_url TEXT,safe_harbor TEXT,parsed_at TEXT);
        CREATE TABLE secret_hits(id INTEGER PRIMARY KEY AUTOINCREMENT,repo TEXT,
            path TEXT,rule TEXT,verified_bool INTEGER,
            status TEXT DEFAULT 'UNREVIEWED',found_at TEXT);
        CREATE TABLE alerts(id INTEGER PRIMARY KEY AUTOINCREMENT,type TEXT,
            payload_json TEXT,channel TEXT,sent_at TEXT);
        CREATE TABLE runs(id INTEGER PRIMARY KEY AUTOINCREMENT,module TEXT,
            started_at TEXT,finished_at TEXT,status TEXT,
            new_items INTEGER DEFAULT 0,changed_items INTEGER DEFAULT 0);
        CREATE TABLE state(key TEXT PRIMARY KEY,value TEXT);
        """
    )
    c.execute(
        "INSERT INTO programs(name,platform,reward_max,source) VALUES('RealBounty','immunefi',50000,'manual')"
    )
    c.execute("INSERT INTO programs(name,policy_url,source) VALUES('ACME hit','https://x/a','news')")
    c.execute("INSERT INTO programs(name,policy_url,source) VALUES('OldWithScope','https://x/b','news')")
    c.execute("INSERT INTO scopes(program_id,kind,value) VALUES(3,'domain','old.test')")
    c.commit()
    c.close()

    monkeypatch.setenv("TAUNET_DB", DB)
    from taunet.core.db import init_db, connection

    init_db()  # should create security_news + migrate

    with connection() as cn:
        progs = cn.execute("SELECT id,name,source FROM programs ORDER BY id").fetchall()
        news = cn.execute("SELECT COUNT(*) AS c FROM security_news").fetchone()["c"]

    sources = {p["source"] for p in progs}
    names = [p["name"] for p in progs]
    # Only the real bounty and the news program WITH a scope survive.
    assert "RealBounty" in names
    assert "ACME hit" not in names  # headline removed from programs
    assert "OldWithScope" in names  # kept because it had scopes
    assert "news" not in sources    # no source-level news targets remain
    assert news >= 1                # the headline lives in security_news now