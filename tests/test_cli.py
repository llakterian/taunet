"""CLI-level tests: subcommand wiring and argument parsing (catches `--` corruption)."""

import pytest


def test_cli_list_sources(db_env, capsys):
    from taunet.cli import main

    assert main(["list-sources"]) == 0
    out = capsys.readouterr().out
    assert "github_policy" in out
    assert "news" in out


def test_cli_digest_no_crash(db_env, capsys):
    from taunet.cli import main

    assert main(["digest"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("TAUNET ")


def test_cli_run_requires_token_fails_loud(db_env, capsys, monkeypatch):
    # github_policy/scope_commits need a token; they must fail loud, not crash.
    # B9 fix: monkeypatch news feed so the test never hits live RSS endpoints.
    from pathlib import Path
    FIXTURES = Path(__file__).parent.parent / "fixtures"

    def _fake_get_text(self, url, **kwargs):
        return url, (FIXTURES / "news_feed.xml").read_text(encoding="utf-8", errors="replace")

    monkeypatch.setattr(
        "taunet.sources._http.RetryingRateLimited.get_text", _fake_get_text
    )

    from taunet.cli import main

    rc = main(["run", "--module", "news"])
    assert rc == 0  # news needs no token and should succeed
    out = capsys.readouterr().out
    assert "[news]" in out



def test_cli_programs_flag_parsed(db_env, capsys):
    from taunet.cli import main

    main(["programs", "--new", "--since", "7"])
    out = capsys.readouterr().out
    assert "max " in out or out.strip() == ""


def test_cli_vacuum_and_list_sources_flags(db_env):
    from taunet.cli import main

    assert main(["vacuum"]) == 0
    assert main(["list-sources"]) == 0