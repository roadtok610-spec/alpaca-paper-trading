"""Hermetic E2E harness (step 1, Data report #ops
ts 1798613232.484769; QA additions ts 1798613802.957419).

One stateful fake R2 transport backs the real writer/store
code paths, so a scenario can run several sequential ticks
over shared state -- ingest -> triage -> decide -> re-ingest
-> dedupe -- with no network, no secrets, and no dispatch.
The fake speaks just enough S3 (Get/List/Put/Delete) for
``pipeline.ingest.writer``; signing still happens in the
real client, against the obviously-fake test credentials
below, and the transport records only (method, key) pairs,
never headers, so no credential material can leak into a
test report.

Fixture provenance (QA addition 2): every fixture a
scenario replays is stamped here -- source, capture date,
capture vantage, terms reading relied on. A fixture without
an entry does not belong in a scenario. No article-body
fixture is captured or replayed: that stays Ben-gated
(#ben-action-items, Primary ts 1798614431.361219); feed
payloads need their per-source terms check before capture,
so step 1 replays only the long-standing synthetic fixture.
"""
import os
import urllib.parse
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from pipeline.ingest.caps import CapCounter
from pipeline.ingest.writer import (
    make_r2_read_store,
    make_r2_store,
    make_writer,
)

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")

FIXTURE_PROVENANCE = {
    "google-news-basic.xml": {
        "source": "synthetic Google News RSS shape, hand-written "
                  "for PR 1 (publisher.example / other.example "
                  "items); not a captured payload",
        "capture_date": None,
        "capture_vantage": "none -- synthetic, no fetch made",
        "terms_reading": "none relied on; no real feed content, "
                         "no article body",
    },
}

# Obviously-fake config so the real SigV4 client constructs;
# the transport below never leaves the process.
FAKE_ENV = {
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "R2_ACCESS_KEY_ID": "fake-access-key-for-tests",
    "R2_SECRET_ACCESS_KEY": "fake-secret-key-for-tests-only",
}

ARTICLE_BODY = ("<html><body><article><p>" + "word " * 80
                + "</p></article></body></html>")


class FakeR2Transport:
    """Stateful in-memory R2 at the transport seam.

    ``now`` is the scenario clock: objects Put carry it as
    LastModified, so pending-age classification in dedupe
    sees the same timeline the scenario drives. Listing
    returns one untruncated page (scenarios stay far below
    the 1000-key page); a prefix matching more keys than
    that fails loud here rather than silently truncating.
    """

    def __init__(self, now):
        self.now = now
        self.objects = {}  # key -> (body bytes, last_modified)
        self.calls = []    # (method, key-or-prefix), no headers

    def keys(self, prefix=""):
        return sorted(k for k in self.objects
                      if k.startswith(prefix))

    def __call__(self, method, url, headers, body, timeout):
        parsed = urllib.parse.urlsplit(url)
        path = urllib.parse.unquote(parsed.path).lstrip("/")
        _bucket, _, key = path.partition("/")
        query = urllib.parse.parse_qs(parsed.query)
        if method == "GET" and "list-type" in query:
            prefix = query.get("prefix", [""])[0]
            self.calls.append(("LIST", prefix))
            return 200, {}, self._list_xml(prefix)
        self.calls.append((method, key))
        if method == "GET":
            if key not in self.objects:
                return 404, {}, (b"<Error><Code>NoSuchKey</Code>"
                                 b"</Error>")
            return 200, {}, self.objects[key][0]
        if method == "PUT":
            self.objects[key] = (bytes(body or b""), self.now)
            return 200, {"ETag": '"fake"'}, b""
        if method == "DELETE":
            self.objects.pop(key, None)
            return 204, {}, b""
        return 405, {}, b""

    def _list_xml(self, prefix):
        keys = self.keys(prefix)
        if len(keys) > 1000:
            raise AssertionError(
                "fake listing prefix %r matches %d keys; the "
                "one-page fake cannot prove completeness"
                % (prefix, len(keys)))
        contents = "".join(
            "<Contents><Key>%s</Key><Size>%d</Size>"
            "<LastModified>%s</LastModified></Contents>" % (
                escape(key), len(self.objects[key][0]),
                self.objects[key][1].astimezone(
                    timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
            for key in keys)
        return ("<ListBucketResult><IsTruncated>false"
                "</IsTruncated>" + contents
                + "</ListBucketResult>").encode("utf-8")


class FixtureFeedTransport:
    """Serves one provenance-stamped fixture feed per fetch."""

    def __init__(self, fixture_name):
        if fixture_name not in FIXTURE_PROVENANCE:
            raise AssertionError(
                "fixture %r has no provenance stamp in "
                "e2e_harness.FIXTURE_PROVENANCE; stamp source / "
                "capture date / vantage / terms reading before "
                "replaying it" % (fixture_name,))
        with open(os.path.join(FIXTURES, fixture_name),
                  "rb") as fh:
            self.body = fh.read()
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        return 200, {}, self.body


class ArticleTransport:
    """Robots-404 + one synthetic article body for scrapes."""

    def __init__(self):
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return 404, {}, b""
        return 200, {"Content-Type": "text/html"}, \
            ARTICLE_BODY.encode("utf-8")


class FakeStore:
    """Scenario facade: one transport, real writer/stores.

    Each dispatch gets a fresh caps ledger (as production
    does); state carries only through the fake objects.
    """

    def __init__(self, now):
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise ValueError("scenario clock must be aware")
        self.transport = FakeR2Transport(now)

    @property
    def now(self):
        return self.transport.now

    @now.setter
    def now(self, moment):
        self.transport.now = moment

    def keys(self, prefix=""):
        return self.transport.keys(prefix)

    def writer(self, caps=None):
        return make_writer(
            "write", True, caps=caps or CapCounter(),
            environ=dict(FAKE_ENV), transport=self.transport,
            clock=lambda: self.now)

    def store(self, caps=None):
        return make_r2_store(
            "write", True, caps=caps or CapCounter(),
            environ=dict(FAKE_ENV), transport=self.transport,
            clock=lambda: self.now)

    def read_store(self):
        return make_r2_read_store(
            environ=dict(FAKE_ENV), transport=self.transport,
            clock=lambda: self.now)
