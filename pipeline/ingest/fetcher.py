"""Feed fetching: HTTPS GET with conditional requests, per-host caps,
bounded retries, and an explicit timeout.

Retries are bounded and counted inside the per-host cap; only 5xx and
transport errors are retried (4xx fails fast). Conditional requests
(ETag / If-Modified-Since) are supported through a caller-held state
dict; cross-run persistence of that state lands with scheduled runs
(Phase 4), so a first manual dry run always fetches fresh.
"""
import time
import urllib.request
from dataclasses import dataclass


class FetchError(Exception):
    """A feed fetch failed after bounded retries."""

    def __init__(self, message, reason="fetch_failed"):
        super().__init__(message)
        self.reason = reason


class HostLimitExceeded(Exception):
    """Per-host concurrency cap reached."""


@dataclass
class FetchResult:
    status: int
    body: bytes
    etag: str = None
    last_modified: str = None
    not_modified: bool = False


class Transport:
    """A GET transport. Tests substitute fakes; production uses urllib."""

    def get(self, url, headers, timeout):
        raise NotImplementedError


class UrllibTransport(Transport):
    """Real HTTPS GET via urllib (the only network access in ingest)."""

    def get(self, url, headers, timeout):
        request = urllib.request.Request(url, headers=headers,
                                         method="GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                return (resp.status, dict(resp.headers.items()),
                        resp.read())
        except urllib.error.HTTPError as exc:
            return (exc.code, dict(exc.headers.items()),
                    exc.read() if exc.fp else b"")


def conditional_headers(state):
    """If-None-Match / If-Modified-Since headers from stored state."""
    if not state:
        return {}
    headers = {}
    etag, last_modified = state
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    return headers


def update_conditional_state(state, url, result):
    """Store ETag / Last-Modified from a 200 for the next fetch."""
    if result.status == 200:
        state[url] = (result.etag, result.last_modified)


def min_interval_seconds(rate_limit_per_minute):
    """Minimum seconds between fetches at a per-host rate limit."""
    return 60.0 / max(1, rate_limit_per_minute)


class HostLimiter:
    """Per-host concurrency cap (context manager, non-blocking)."""

    def __init__(self, max_concurrent=1):
        self.max_concurrent = max_concurrent
        self._in_flight = {}

    def acquire(self, host):
        return _HostLease(self, host)

    def _enter(self, host):
        current = self._in_flight.get(host, 0)
        if current >= self.max_concurrent:
            raise HostLimitExceeded(
                "host %s at concurrency cap %d" % (host,
                                                   self.max_concurrent))
        self._in_flight[host] = current + 1

    def _exit(self, host):
        self._in_flight[host] = max(0, self._in_flight.get(host, 1) - 1)


class _HostLease:
    def __init__(self, limiter, host):
        self.limiter = limiter
        self.host = host

    def __enter__(self):
        self.limiter._enter(self.host)
        return self

    def __exit__(self, *exc):
        self.limiter._exit(self.host)
        return False


def fetch_feed(url, transport, *, conditional_state=None, timeout=10,
               max_attempts=3, sleep=time.sleep, extra_headers=None):
    """GET a feed with conditional requests and bounded retries.

    extra_headers carries per-source headers (e.g. API auth read from
    the environment by the caller). Values are never logged here:
    error messages name the URL and status only.
    """
    headers = {"User-Agent": "alpaca-paper-trading-news-ingest/1.0",
               "Accept": "application/rss+xml, application/xml, text/xml"}
    if extra_headers:
        headers.update(extra_headers)
    headers.update(conditional_headers(
        (conditional_state or {}).get(url)))
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            status, resp_headers, body = transport.get(url, headers,
                                                       timeout)
        except Exception as exc:  # transport error: retryable
            last_error = FetchError("transport error on %s: %s"
                                    % (url, exc), reason="transport_error")
            if attempt < max_attempts:
                sleep(1.0 * attempt)
            continue
        etag = resp_headers.get("ETag") or resp_headers.get("etag")
        last_modified = (resp_headers.get("Last-Modified")
                         or resp_headers.get("last-modified"))
        if status == 200:
            return FetchResult(200, body, etag, last_modified, False)
        if status == 304:
            return FetchResult(304, b"", etag, last_modified, True)
        if 400 <= status < 500:
            raise FetchError("feed %s returned HTTP %d" % (url, status),
                             reason="http_%d" % status)
        last_error = FetchError("feed %s returned HTTP %d" % (url, status),
                                reason="http_%d" % status)
        if attempt < max_attempts:
            sleep(1.0 * attempt)
    raise last_error
