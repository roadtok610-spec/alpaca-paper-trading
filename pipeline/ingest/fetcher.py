"""Feed fetching: HTTPS GET with conditional requests, per-host caps,
bounded retries, and an explicit timeout.

Retries are bounded and counted inside the per-host cap; only 5xx and
transport errors are retried (4xx fails fast). Conditional requests
(ETag / If-Modified-Since) are supported through a caller-held state
dict; cross-run persistence of that state lands with scheduled runs
(Phase 4), so a first manual dry run always fetches fresh.
"""
import http.client
import ipaddress
import socket
import ssl
import time
import urllib.parse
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
    """A GET/POST transport. Tests substitute fakes; production
    uses urllib (GET) or the pinned no-follow transport (GET+POST
    for the scraper, which needs a POST for the Google News
    batchexecute RPC)."""

    def get(self, url, headers, timeout):
        raise NotImplementedError

    def post(self, url, headers, body, timeout):
        raise NotImplementedError


class UrllibTransport(Transport):
    """Real HTTPS GET via urllib (the only network access in ingest)."""

    def get(self, url, headers, timeout):
        return self._request("GET", url, headers, timeout)

    def post(self, url, headers, body, timeout):
        return self._request("POST", url, headers, timeout,
                             body=body)

    def _request(self, method, url, headers, timeout, body=None):
        request = urllib.request.Request(
            url, headers=headers, method=method, data=body)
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
               max_attempts=3, sleep=time.sleep, extra_headers=None,
               body=None):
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
            if body is None:
                status, resp_headers, resp_body = transport.get(
                    url, headers, timeout)
            else:
                status, resp_headers, resp_body = transport.post(
                    url, headers, body, timeout)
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
            return FetchResult(200, resp_body, etag, last_modified, False)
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


# --- No-follow transport for the scraper (Actions wiring) ----------
# The scraper core follows redirects manually and re-checks
# robots.txt per hop, so its transport must return the response
# for the exact URL requested and never follow a redirect itself
# (UrllibTransport follows inside urllib and would skip the
# per-hop check). Two duties the scraper docstring assigns here:
#
# - DNS-rebinding defence: resolve the host, refuse if ANY answer
#   is non-public (a mixed answer set is how rebinding hides),
#   then connect to a checked address -- never re-resolve at
#   connect time. TLS still verifies against the hostname
#   (SNI + certificate), only the dialled address is pinned.
# - Response-size limit: read at most max_bytes + 1 and refuse
#   larger bodies with a named reason instead of buffering an
#   unbounded page into the runner.
MAX_RESPONSE_BYTES = 2_000_000


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTP to a pre-checked IP; Host header stays the hostname."""

    def __init__(self, host, ip, port, timeout):
        super().__init__(host, port=port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection(
            (self._ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to a pre-checked IP; SNI/cert check use the hostname."""

    def __init__(self, host, ip, port, timeout):
        super().__init__(host, port=port, timeout=timeout,
                         context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        raw = socket.create_connection(
            (self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(
            raw, server_hostname=self.host)


def _default_resolver(host, port):
    return [info[4][0] for info in socket.getaddrinfo(
        host, port, proto=socket.IPPROTO_TCP)]


class NoFollowTransport(Transport):
    """GET/POST that never follows redirects, pins DNS, caps body
    size.

    Returns ``(status, headers, body)`` for the exact URL, 3xx
    included, so the scraper's manual redirect handling sees
    every hop. ``resolver`` and ``connection_factory`` are test
    seams; production resolves via getaddrinfo and dials the
    pinned connections above.
    """

    def __init__(self, max_bytes=MAX_RESPONSE_BYTES, resolver=None,
                 connection_factory=None):
        if not isinstance(max_bytes, int) \
                or isinstance(max_bytes, bool) or max_bytes <= 0:
            raise ValueError(
                "max_bytes must be a positive int, got %r"
                % (max_bytes,))
        self.max_bytes = max_bytes
        self.resolver = resolver or _default_resolver
        self.connection_factory = connection_factory

    def _checked_ips(self, host, port):
        try:
            answers = self.resolver(host, port)
        except Exception as exc:
            raise FetchError(
                "DNS resolution failed for %s: %s" % (host, exc),
                reason="dns_resolution_failed")
        if not answers:
            raise FetchError(
                "DNS returned no addresses for %s" % host,
                reason="dns_resolution_failed")
        ips = []
        for answer in answers:
            try:
                ip = ipaddress.ip_address(answer)
            except ValueError:
                raise FetchError(
                    "DNS answer %r for %s is not an IP address"
                    % (answer, host), reason="dns_answer_invalid")
            if not ip.is_global:
                # Any non-public answer poisons the set: refuse
                # rather than picking the public-looking one.
                raise FetchError(
                    "DNS answer %s for %s is not a public "
                    "address; refusing (rebinding defence)"
                    % (answer, host), reason="dns_non_public")
            if answer not in ips:
                ips.append(answer)
        return ips

    def _open(self, scheme, host, ip, port, timeout):
        if self.connection_factory is not None:
            return self.connection_factory(
                scheme, host, ip, port, timeout)
        if scheme == "https":
            return _PinnedHTTPSConnection(host, ip, port, timeout)
        return _PinnedHTTPConnection(host, ip, port, timeout)

    def get(self, url, headers, timeout):
        return self._request("GET", url, headers, timeout)

    def post(self, url, headers, body, timeout):
        """POST that never follows redirects, same pinning and
        size cap as GET. Used only by the Google News decoder
        for the batchexecute RPC (one POST per survivor)."""
        if isinstance(body, str):
            body = body.encode("utf-8")
        return self._request("POST", url, headers, timeout,
                             body=body)

    def _request(self, method, url, headers, timeout, body=None):
        try:
            parts = urllib.parse.urlparse(url)
            hostname = parts.hostname
            explicit_port = parts.port
        except ValueError:
            # Malformed URL/port (e.g. out-of-range port raises
            # bare ValueError from parts.port): named refusal,
            # never an uncaught crash (Data BLOCK on #300).
            raise FetchError(
                "refusing malformed URL %r" % (url,),
                reason="invalid_url")
        if parts.scheme not in ("http", "https") or not hostname:
            raise FetchError(
                "refusing non-http(s) URL %r" % (url,),
                reason="invalid_url")
        if parts.username or parts.password:
            raise FetchError(
                "refusing URL with userinfo for host %s"
                % hostname, reason="invalid_url")
        host = hostname
        # Scheme-default ports only (Primary ruling on #300):
        # survivor URLs come from feed content, and arbitrary
        # public IP:port GETs would make this a port-probe of
        # third-party hosts. An explicit default port is fine;
        # any other port is refused before DNS or fetch. A
        # future source needing one gets a recorded exception.
        port = 443 if parts.scheme == "https" else 80
        if explicit_port is not None and explicit_port != port:
            raise FetchError(
                "refusing non-default port %d for %s URL %r"
                % (explicit_port, parts.scheme, url),
                reason="invalid_url")
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        # Caller headers may not override Host or the identity
        # encoding the size cap relies on (Data nit on #300).
        request_headers = {
            key: value for key, value in (headers or {}).items()
            if key.lower() not in ("host", "accept-encoding")}
        request_headers["Accept-Encoding"] = "identity"
        request_headers.setdefault("Connection", "close")
        last_error = None
        for ip in self._checked_ips(host, port):
            conn = self._open(parts.scheme, host, ip, port, timeout)
            try:
                if body is None:
                    conn.request(method, path,
                                 headers=request_headers)
                else:
                    conn.request(method, path, body=body,
                                 headers=request_headers)
                resp = conn.getresponse()
                resp_body = resp.read(self.max_bytes + 1)
                if len(resp_body) > self.max_bytes:
                    raise FetchError(
                        "response from %s exceeds %d bytes; "
                        "refusing to buffer it"
                        % (host, self.max_bytes),
                        reason="response_too_large")
                return (resp.status,
                        dict(resp.getheaders()), resp_body)
            except FetchError:
                raise
            except Exception as exc:
                last_error = exc
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        raise FetchError(
            "connect to %s failed on every checked address: %s"
            % (host, last_error), reason="transport_error")
