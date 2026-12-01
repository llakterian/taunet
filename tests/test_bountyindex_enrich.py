"""Free enrichment from public bounty.index program pages."""

from taunet.sources.bountyindex_enrich import parse_program_page, to_usd

PAGE = """<html><body>
<p>bounty.index · partenaprofessionalvdp · vdp open</p>
<p>payout $500 - $3000 safe harbor yes response 48h</p>
<details><summary>raw source payload</summary><pre>{
  "id": "73777d40",
  "url": "https://www.intigriti.com/programs/partenaprofessional/detail",
  "name": "Partena Professional VDP",
  "status": "open",
  "targets": {"in_scope": [
    {"type": "wildcard", "endpoint": "*.partena-professional.be"},
    {"type": "domain", "endpoint": "app.partena.be"}
  ]},
  "max_bounty": {"value": 3000, "currency": "EUR"},
  "min_bounty": {"value": 500, "currency": "EUR"}
}</pre></details>
</body></html>
"""


def test_parse_program_page_extracts_payload_and_signals():
    item = parse_program_page(PAGE)
    assert item is not None
    assert item["name"] == "Partena Professional VDP"
    assert item["primary_url"].startswith("https://www.intigriti.com/")
    assert item["max_value"] == 3000
    assert item["currency"] == "EUR"
    assert item["safe_harbor"] == 1
    assert item["model"] == "vdp"
    assert item["targets"] == ["*.partena-professional.be", "app.partena.be"]


def test_parse_program_page_returns_none_without_payload():
    assert parse_program_page("<html>no payload here</html>") is None


def test_currency_conversion():
    assert to_usd(3000, "EUR") == 3240
    assert to_usd(1000, "USD") == 1000
    assert to_usd(1000, None) == 1000
