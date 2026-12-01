"""Tests for the shared _http client: retry/backoff on transient errors."""

import pytest


def test_http_retries_429_then_succeeds(monkeypatch):
    from taunet.sources._http import RetryingRateLimited
    import urllib.request

    calls = {"n": 0}

    class FakeResp:
        url = "http://x"
        def geturl(self):
            return "http://x"
        def read(self, n=-1):
            return b"hello"

    fake = FakeResp()

    def fake_urlopen(req, timeout=0, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "slow down", {}, None)
        return fake

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr("taunet.sources._http.time.sleep", lambda _: None)

    c = RetryingRateLimited(requests_per_min=60)
    final, body = c.get_text("http://x")
    assert body == "hello"
    assert calls["n"] == 2


def test_http_raises_on_404():
    import urllib.request

    from taunet.sources._http import RetryingRateLimited

    def fake_urlopen(req, timeout=0, **kw):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    import taunet.sources._http as _h

    original = _h.urllib.request.urlopen
    _h.urllib.request.urlopen = fake_urlopen
    try:
        c = RetryingRateLimited(requests_per_min=60)
        with pytest.raises(urllib.error.HTTPError):
            c.get_text("http://x")
    finally:
        _h.urllib.request.urlopen = original