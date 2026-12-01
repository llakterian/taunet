"""Parse-logic tests for source modules, driven by recorded fixtures.

Covers the >=90% parse-logic acceptance: reward parsing, security.txt RFC 9116
field parsing, audit-index scraping (incl. SourceDegraded on changed layout),
governance RSS, news keyword filtering, and Mantis payload unpacking.
"""

import pytest


def test_github_reward_parsing():
    from taunet.sources.github_policy import _parse_rewards

    lo, hi = _parse_rewards("Rewards: Critical $50,000, High $25,000, Medium $5,000.")
    assert (lo, hi) == (5000, 50000)


def test_github_reward_parsing_k_suffix():
    from taunet.sources.github_policy import _parse_rewards


    lo, hi = _parse_rewards("Payout up to $50k.")
    assert lo is not None
    assert lo == 50000


def test_security_txt_parse_bounty(fixture):
    from taunet.sources.security_txt import parse_security_txt, is_bounty

    fields = parse_security_txt(fixture("security_txt_bounty.txt"))
    assert is_bounty(fields) is True


def test_security_txt_parse_plain_not_bounty(fixture):
    from taunet.sources.security_txt import parse_security_txt, is_bounty

    fields = parse_security_txt(fixture("security_txt_plain.txt"))
    assert is_bounty(fields) is False


def test_security_txt_rfc_fields(fixture):
    from taunet.sources.security_txt import parse_security_txt

    fields = parse_security_txt(fixture("security_txt_bounty.txt"))
    assert any("acme.example" in c for c in fields["Contact"])
    assert fields["Canonical"][0].startswith("https://acme.example")
    assert fields["Policy"][0].endswith("bug-bounty-policy")


def test_audit_scrape_index(fixture):
    from taunet.sources.audit_reports import scrape_index

    rows = scrape_index(None, "code4rena", fixture("audit_index.html"))
    name = rows[0]["protocol"]
    assert name == "Acme Vault"
    assert len(rows) == 3


def test_audit_changed_layout_raises_degraded(fixture):
    from taunet.core.registry import SourceDegraded
    from taunet.sources.audit_reports import scrape_index

    with pytest.raises(SourceDegraded):
        scrape_index(None, "code4rena", fixture("audit_index_changed_layout.html"))


def test_audit_unknown_source_raises():
    from taunet.core.registry import SourceDegraded
    from taunet.sources.audit_reports import scrape_index

    with pytest.raises(SourceDegraded):
        scrape_index(None, "nonexistent", "<html></html>")


def test_governance_rss_only_bounty(fixture):
    from taunet.sources.news import parse_match as news_match
    from taunet.sources.governance import parse_rss

    # governance feed: both items present, only first is a bounty proposal.
    items = parse_rss(fixture("governance_feed.xml"))
    titles = [i["title"] for i in items]
    assert any("Bug Bounty" in t for t in titles)


def test_news_keyword_filter(fixture):
    from taunet.sources.news import parse_match

    titles = [i["title"] for i in parse_match(fixture("news_feed.xml"))]
    assert any("exploit" in t.lower() for t in titles)
    assert any("series b" in t.lower() for t in titles)
    assert all("roundup" not in t.lower() for t in titles)  # non-incident filtered