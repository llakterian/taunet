"""Shared pytest fixtures. Each test run uses an isolated SQLite DB in a tmp dir."""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"

# Make the package importable when running pytest from any dir.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture()
def db_env(tmp_path, monkeypatch):
    """Point the DB to a fresh temp file for the duration of a test."""
    dbfile = tmp_path / "test.db"
    monkeypatch.setenv("TAUNET_DB", str(dbfile))
    from taunet.core.db import init_db, transaction, connection

    init_db()
    yield dbfile
    try:
        connection().close()
    except Exception:
        pass


@pytest.fixture()
def config(tmp_path):
    from taunet.config import Config

    return Config({}, None)


@pytest.fixture()
def fixture(tmp_path):
    def _read(name: str) -> str:
        return (FIXTURES / name).read_text(encoding="utf-8")

    return _read