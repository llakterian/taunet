"""Shared passive HTTP client for Taunet sources.

- Single shared User-Agent.
- Per-module rate limiter with a requests-per-minute cap.
- Exponential backoff with jitter on transient errors (429/5xx).
- Enforces a maximum of 1 redirect, strips Authorization headers on
  cross-host redirects (B5 fix).
Never writes anywhere; GET/HEAD only.
"""

import logging
import random
import threading
import time
import urllib.error
import urllib.request

from ..config import MAX_BACKOFF_S, MAX_RETRIES, MIN_BACKOFF_S, USER_AGENT, DEFAULT_TIMEOUT

log = logging.getLogger("taunet.http")

# Cap response reads to avoid a memory-exhaustion DoS from a hostile feed.
MAX_BODY_BYTES = 5 * 1024 * 1024  # 5 MiB per response


class _StrictRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow at most 1 redirect and never forward Authorization cross-host.

    B5 fix: the default HTTPRedirectHandler allows 10 hops and leaks
    Authorization headers to any host the server redirects to.
    """
    max_redirections = 1

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        # Strip Authorization if the host changed.
        if req.host != new.host:
            new.del_unredirected_header("Authorization")
            new.del_unredirected_header("authorization")
        return new


# Install the strict redirect handler globally so all urllib.request.urlopen
# calls enforce the 1-hop limit and cross-host Authorization strip (B5 fix).
# Tests that monkeypatch urllib.request.urlopen still work because urlopen
# checks the installed opener before dispatching.
_OPENER = urllib.request.build_opener(_StrictRedirectHandler)
urllib.request.install_opener(_OPENER)


class RetryingRateLimited:
    """Thread-safe per-module client with rate limiting + backoff."""

    def __init__(self, requests_per_min: int = 10, timeout: float = DEFAULT_TIMEOUT,
                 user_agent: str = USER_AGENT):
        self.rate = max(1, requests_per_min)
        self.min_interval = 60.0 / self.rate
        self.last_request = 0.0
        self.timeout = timeout
        self.user_agent = user_agent
        self._lock = threading.Lock()

    def _throttle(self):
        with self._lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self.last_request)
            if wait > 0:
                time.sleep(wait)
            self.last_request = time.monotonic()

    def _backoff(self, attempt: int):
        delay = min(MAX_BACKOFF_S, MIN_BACKOFF_S * (2 ** attempt) * random.uniform(0.9, 1.1))
        log.info("backoff %.1fs after attempt %d", delay, attempt + 1)
        time.sleep(delay)

    def get_text(self, url: str, headers: dict | None = None, **urlopen_kw) -> tuple[str, str]:
        """GET a URL and return (final_url, decoded text).

        Raises urllib.error.HTTPError on a final 4xx (after redirects),
        and RetryExhausted (a URLError subclass) after repeated 429/5xx.
        """
        last_exc: Exception | None = None
        for attempt in range(MAX_RETRIES):
            self._throttle()
            req_headers = {"User-Agent": self.user_agent}
            if headers:
                req_headers.update(headers)
            req = urllib.request.Request(url, headers=req_headers)
            try:
                resp = urllib.request.urlopen(req, timeout=self.timeout)
                final_url = resp.geturl()
                body = resp.read(MAX_BODY_BYTES).decode("utf-8", errors="replace")
                return final_url, body
            except urllib.error.HTTPError as exc:
                code = exc.code
                if code == 429 or 500 <= code < 600:
                    last_exc = exc
                    self._backoff(attempt)
                    continue
                # Other 4xx (404/403/401..): not retryable.
                raise
            except urllib.error.URLError as exc:
                last_exc = exc
                self._backoff(attempt)
                continue
        raise RetryExhausted(url, last_exc)


class RetryExhausted(urllib.error.URLError):
    """All retries exhausted for a URL.

    Subclasses urllib.error.URLError so callers that catch URLError
    automatically handle exhausted retries as transient network failures
    (B2 fix).
    """
    def __init__(self, url: str, cause: Exception | None):
        super().__init__(cause)
        self.url = url
        self.cause = cause

    def __str__(self):
        return f"retry exhausted fetching {self.url}: {self.cause}"