"""Google News URL decoder -- vendored minimal core.

Upstream: SSujitX/google-news-url-decoder (PyPI package name
``googlenewsdecoder``), version 0.2.2, commit
990bf393f0c0717988c6456c641a2c6af252b599,
https://github.com/SSujitX/google-news-url-decoder, MIT Licence,
Copyright (c) 2024 Sujit Biswas:

    MIT License

    Permission is hereby granted, free of charge, to any person
    obtaining a copy of this software and associated documentation
    files (the "Software"), to deal in the Software without
    restriction, including without limitation the rights to use,
    copy, modify, merge, publish, distribute, sublicense, and/or
    sell copies of the Software, and to permit persons to whom the
    Software is furnished to do so, subject to the following
    conditions:

    The above copyright notice and this permission notice shall be
    included in all copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
    EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES
    OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
    NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
    HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
    WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
    FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR
    OTHER DEALINGS IN THE SOFTWARE.

    (Full licence text kept in this header per the MIT condition
    above; the upstream LICENSE file carries the same text.)

How it works (upstream, proved live 2026-09-21 per the upstream
AGENTS.md): a current Google News article id (``AU_yqL...``) is
opaque -- no publisher URL is embedded in it, so the offline
base64 decode the old format allowed does not work. The decoder
fetches the article splash page
``https://news.google.com/rss/articles/{id}?hl=&gl=&ceid=``
(which returns 200; ``/articles/{id}`` and ``/read/{id}`` 302 to
a sorry page from non-browser clients) and reads the
``data-n-a-sg`` signature and ``data-n-a-ts`` timestamp from it,
then POSTs one ``batchexecute`` RPC (``Fbv4je`` / ``garturlreq``)
and reads the publisher URL out of the ``garturlres`` row. That
endpoint is undocumented; using it here is Ben's explicit terms
ruling (Dec 24, 2026, via Primary), which supersedes the
direct-outlet-RSS ruling and the earlier #306 mechanism guesses
(CBMi decode and interstitial parse, both BLOCKed by Data after
live probes: 0/16 tokens decodable, interstitial is the full
Google News app shell with no publisher link).

Adaptations from upstream (this is a vendor, not a dependency):
- Stdlib only. Upstream needs ``httpx[http2,socks]`` and
  ``selectolax``; here the transport is injected (the scraper's
  no-follow transport, extended with POST) and the signature
  parse is regex-only (upstream's own fallback path -- the
  selectolax node lookup reads the same attributes).
- No async variant and no multi-URL batch POST. Decode is
  per-survivor and sequential, so each survivor gets its own
  counted reason and a 429 backs off that survivor only: one
  params GET + one RPC POST per survivor. That costs more POSTs
  than upstream's shared POST; the trade is per-survivor
  attribution, which is what the triage report counts.
- Upstream returns ``success`` / ``message`` dicts. Here every
  failure is one of the counted reasons -- ``signature_missing``
  (the splash page has no ``data-n-a-sg`` / ``data-n-a-ts``,
  i.e. Google changed the page), ``rpc_shape_changed`` (the
  batchexecute response has no ``garturlres`` row, no usable URL,
  or is unparseable), ``decode_429`` (429/503 throttling,
  retried with backoff first), ``decode_failed`` (transport
  error, other HTTP status, invalid URL). Never silent, never
  relabelled ``robots_disallowed``: the robots check runs
  afterwards, against the resolved publisher URL.
- Decode requests are not robots-gated: the splash page is
  Google's own page, fetched to obtain the signature the RPC
  needs. The robots check applies to the resolved publisher
  origin, exactly as for a direct publisher link.
- Decode pacing is sequential + 429 backoff (5s, then 10s)
  + a 5s floor between successive survivors' decode starts
  (``INTER_SURVIVOR_PACING_SECONDS``, enforced by the
  scraper). Decoder requests are NOT paced by any publisher's
  robots Crawl-delay: crawl-delay applies only at the
  resolved publisher origin, after decode, to article
  fetches there.
"""
import json
import re
import time
import urllib.parse

BATCHEXECUTE_URL = ("https://news.google.com/_/DotsSplashUi/data/"
                    "batchexecute")
RSS_ARTICLE_URL = "https://news.google.com/rss/articles/{id}"
USER_AGENT = "alpaca-paper-trading-news-ingest/1.0"

# Same-origin hops allowed while fetching the splash page
# (upstream follows up to 3).
MAX_PARAMS_HOPS = 3
# 429/503 retries per request (initial attempt + 2 retries).
# Backoff waits are BACKOFF_BASE_SECONDS * 2**attempt: 5s, then
# 10s. Data's Dec 24 live probe got batchexecute 429 on every
# attempt (signature extraction OK 4/4); 1s/2s was too short
# against a Google throttle window, so the base is 5s. The
# numbers are also bounded by the triage job's 5-minute Actions
# timeout: 16 survivors all throttled on the RPC wait at most
# 16 * (5 + 10) = 240s of backoff, so the run still finishes
# and reports counted decode_429 instead of dying on timeout.
MAX_429_RETRIES = 2
BACKOFF_BASE_SECONDS = 5.0
# Floor between decode starts for successive survivors,
# enforced by the scraper (which owns the clock/sleep): decode
# starts are at least this far apart, so 16 sequential decodes
# do not burst at news.google.com. Time already spent fetching
# the previous survivor counts toward the floor; a backoff
# longer than the floor adds no extra pacing wait. Success
# path cost for 16 survivors is at most 15 * 5 = 75s.
INTER_SURVIVOR_PACING_SECONDS = 5.0

_SG = re.compile(r'data-n-a-sg="([^"]+)"')
_TS = re.compile(r'data-n-a-ts="([^"]+)"')

# RPC context block, verbatim from upstream _parse.py: the
# ``garturlreq`` envelope Google's batchexecute RPC expects.
_GARTURLREQ_CTX = [
    ["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1,
     None, None, None, None, None, 0, 1],
    "X",
    "X",
    1,
    [1, 1, 1],
    1,
    1,
    None,
    0,
    0,
    None,
    0,
]


class _Decode429(Exception):
    """Throttled (429/503) after the backoff retries ran out."""


def article_id(source_url):
    """Return the article id from a Google News URL, or None.

    ``/read/``, ``/articles/``, or ``/rss/articles/`` URLs.
    (Upstream _parse.article_id, verbatim logic.)
    """
    try:
        url = urllib.parse.urlparse(source_url)
        path = url.path.split("/")
        if (url.hostname == "news.google.com"
                and len(path) > 1
                and path[-2] in ("articles", "read")):
            return path[-1] or None
    except Exception:
        return None
    return None


def is_google_news_url(url):
    """True for a news.google.com article URL worth decoding."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    return (parsed.hostname == "news.google.com"
            and article_id(url) is not None)


def params_page_url(art_id, source_url=None):
    """Article-page URL that actually returns ``data-n-a-sg``.

    ``/articles/{id}`` and ``/read/{id}`` 302 to ``google.com/sorry``
    from non-browser clients. ``/rss/articles/{id}?hl=&gl=&ceid=``
    returns 200. Locale is copied from ``source_url`` when present.
    (Upstream _parse.params_page_url, verbatim logic.)
    """
    hl, gl, ceid = "en-US", "US", "US:en"
    if source_url:
        qs = urllib.parse.parse_qs(
            urllib.parse.urlparse(source_url).query)
        if qs.get("hl"):
            hl = qs["hl"][0]
        if qs.get("gl"):
            gl = qs["gl"][0]
        if qs.get("ceid"):
            ceid = qs["ceid"][0]
    return (
        "%s?hl=%s&gl=%s&ceid=%s" % (
            RSS_ARTICLE_URL.format(id=art_id),
            urllib.parse.quote(hl, safe=""),
            urllib.parse.quote(gl, safe=""),
            urllib.parse.quote(ceid, safe="")))


def next_google_hop(current, location):
    """Return the next URL if Location stays on news.google.com."""
    if not location:
        return None
    dest = urllib.parse.urljoin(current, location)
    if urllib.parse.urlparse(dest).hostname == "news.google.com":
        return dest
    return None


def parse_signature(html):
    """Read ``data-n-a-sg`` and ``data-n-a-ts`` from an article page.

    Regex-only: upstream reads the same attributes off the
    ``c-wiz > div[jscontroller]`` node via selectolax and falls
    back to these regexes; the regexes alone find the attributes
    wherever they sit in the page, so vendoring drops the
    selectolax dependency without changing what is read.
    Returns ``(signature, timestamp)`` or None.
    """
    sg_m = _SG.search(html)
    ts_m = _TS.search(html)
    if sg_m and ts_m:
        return sg_m.group(1), ts_m.group(1)
    return None


def build_batchexecute_body(items):
    """Build the ``f.req=...`` body for one batchexecute POST.

    items: ``(request_id, article_id, timestamp, signature)``
    tuples. ``request_id`` is the caller's index so the response
    can be matched if Google omits or reorders a row.
    (Upstream _parse.build_batchexecute_body, verbatim logic.)
    """
    envelopes = []
    for req_id, art_id, ts, sig in items:
        inner = [
            "garturlreq",
            _GARTURLREQ_CTX,
            art_id,
            int(ts) if str(ts).isdigit() else ts,
            sig,
        ]
        envelopes.append(
            ["Fbv4je", json.dumps(inner, separators=(",", ":")),
             None, str(req_id)])
    return "f.req=%s" % urllib.parse.quote(
        json.dumps([envelopes], separators=(",", ":")))


def parse_batchexecute(text):
    """Pull ``(request_id, url)`` pairs out of a batchexecute response.

    Raises ValueError (JSON) or KeyError/IndexError/TypeError on a
    response whose shape moved -- the caller maps that to
    ``rpc_shape_changed``. (Upstream _parse.parse_batchexecute,
    verbatim logic.)
    """
    body = text
    if "\n\n" in body:
        body = body.split("\n\n", 1)[1]
    body = body.lstrip()
    if body.startswith(")]}'"):
        body = body.split("\n", 1)[1] if "\n" in body else body[4:]
        body = body.lstrip()
    rows = json.loads(body)
    if rows and rows[-1] and isinstance(rows[-1], list) \
            and rows[-1][0] == "di":
        rows = rows[:-1]
    if rows and isinstance(rows[-1], list) and rows[-1] \
            and rows[-1][0] == "e":
        rows = rows[:-1]

    pairs = []
    for row in rows:
        if not (isinstance(row, list) and len(row) >= 3):
            continue
        payload = row[2]
        if row[0] == "wrb.fr" or row[1] == "Fbv4je":
            if isinstance(payload, str):
                payload = json.loads(payload)
            if isinstance(payload, list) and payload \
                    and payload[0] == "garturlres":
                req_id = None
                for cell in reversed(row[3:]):
                    if cell is not None:
                        req_id = str(cell)
                        break
                pairs.append((req_id, payload[1]))
    return pairs


def _valid_decoded_url(url):
    """A decoded URL worth fetching: http(s), public host, not Google.

    A batchexecute row that hands back a Google URL, a non-http(s)
    URL, or a malformed URL is a shape change, not a publisher.
    """
    if not isinstance(url, str) or not url:
        return False
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") \
            or not parsed.hostname \
            or parsed.username or parsed.password:
        return False
    return parsed.hostname.lower() not in (
        "news.google.com", "google.com", "www.google.com")


def _header(headers, name):
    try:
        items = (headers or {}).items()
    except AttributeError:
        return None
    for key, value in items:
        if isinstance(key, str) and key.lower() == name \
                and isinstance(value, str):
            return value
    return None


class GoogleNewsDecoder:
    """Synchronous per-survivor decoder over an injected transport.

    The transport must be no-follow and return
    ``(status, headers, body)`` for the exact URL requested, with
    ``get(url, headers, timeout)`` and
    ``post(url, headers, body, timeout)`` -- the scraper's
    NoFollowTransport. ``sleep`` is injectable so tests record
    backoff waits instead of sleeping.
    """

    def __init__(self, transport, *, timeout=10,
                 sleep=time.sleep,
                 max_429_retries=MAX_429_RETRIES,
                 backoff_base=BACKOFF_BASE_SECONDS,
                 user_agent=USER_AGENT):
        self.transport = transport
        self.timeout = timeout
        self.sleep = sleep
        self.max_429_retries = max_429_retries
        self.backoff_base = backoff_base
        self.user_agent = user_agent

    def decode(self, source_url):
        """Decode one Google News URL.

        Returns ``(resolved_url, None)`` or ``(None, reason)``
        with reason one of ``signature_missing``,
        ``rpc_shape_changed``, ``decode_429``, ``decode_failed``.
        """
        art_id = article_id(source_url)
        if not art_id:
            return None, "decode_failed"
        html, reason = self._fetch_params_page(art_id, source_url)
        if reason is not None:
            return None, reason
        parsed = parse_signature(html)
        if not parsed:
            return None, "signature_missing"
        signature, timestamp = parsed
        return self._batchexecute(art_id, timestamp, signature)

    def _request(self, method, url, headers, body=None):
        """One transport call with 429/503 backoff.

        Returns ``(status, headers, body)``. Raises _Decode429
        when throttling persists past the retries; transport
        errors propagate to the caller as decode_failed.
        """
        for attempt in range(self.max_429_retries + 1):
            if method == "GET":
                status, resp_headers, resp_body = \
                    self.transport.get(url, headers, self.timeout)
            else:
                status, resp_headers, resp_body = \
                    self.transport.post(url, headers, body,
                                        self.timeout)
            if status not in (429, 503):
                return status, resp_headers, resp_body
            if attempt == self.max_429_retries:
                raise _Decode429(
                    "%s %s throttled after %d attempts"
                    % (method, url, attempt + 1))
            self.sleep(self.backoff_base * (2 ** attempt))

    def _fetch_params_page(self, art_id, source_url):
        """Splash-page HTML, or (None, reason).

        Follows same-origin 302s only (upstream); a hop off
        news.google.com, a non-2xx landing, or a transport error
        is decode_failed, throttling is decode_429.
        """
        current = params_page_url(art_id, source_url)
        response = None
        try:
            for _ in range(MAX_PARAMS_HOPS):
                response = self._request(
                    "GET", current,
                    {"User-Agent": self.user_agent,
                     "Accept": "text/html,application/xhtml+xml"})
                status = response[0]
                if status not in (301, 302, 303, 307, 308):
                    break
                nxt = next_google_hop(
                    current, _header(response[1], "location"))
                if nxt is None:
                    return None, "decode_failed"
                current = nxt
        except _Decode429:
            return None, "decode_429"
        except Exception:
            return None, "decode_failed"
        if response is None or not 200 <= response[0] < 300:
            return None, "decode_failed"
        body = response[2]
        if isinstance(body, bytes):
            return body.decode("utf-8", errors="replace"), None
        if isinstance(body, str):
            return body, None
        return None, "decode_failed"

    def _batchexecute(self, art_id, timestamp, signature):
        """One RPC POST; returns (url, None) or (None, reason)."""
        try:
            status, _headers, body = self._request(
                "POST", BATCHEXECUTE_URL,
                {"User-Agent": self.user_agent,
                 "Content-Type": "application/x-www-form-urlencoded;"
                                 "charset=UTF-8"},
                build_batchexecute_body(
                    [("0", art_id, timestamp, signature)]))
        except _Decode429:
            return None, "decode_429"
        except Exception:
            return None, "decode_failed"
        if not 200 <= status < 300:
            return None, "decode_failed"
        if isinstance(body, bytes):
            text = body.decode("utf-8", errors="replace")
        elif isinstance(body, str):
            text = body
        else:
            return None, "rpc_shape_changed"
        try:
            pairs = parse_batchexecute(text)
        except (ValueError, IndexError, TypeError, KeyError):
            return None, "rpc_shape_changed"
        url = None
        for req_id, candidate in pairs:
            if req_id == "0":
                url = candidate
                break
        if url is None and pairs:
            url = pairs[0][1]
        if url is None or not _valid_decoded_url(url):
            return None, "rpc_shape_changed"
        return url, None
