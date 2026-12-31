"""Hermetic E2E harness (step 1, Data report #ops
ts 1798613232.484769; QA additions ts 1798613802.957419;
step 2 closes Data's three #382 nits, #prs thread
ts 1798638268.001649: provenance contents validated, the
decide step runs the real close dispatch, and the fake
store honours conditional/HEAD semantics; step 3, Primary
ordering #pipeline ts 1798650407.341049: fault injection
on the fake store, closing Data's two #386 nits first --
captured source="none" refused, weak/list ETag
conditionals honoured with S3 comparison rules; step 4
closes Data's #388 nit: an injected Put 500 never masks or
consumes a conditional 412/400 refusal).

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
Step 2 validates stamp *contents*, not presence: a captured
fixture must carry a real capture date and non-empty source /
vantage / terms reading, and only an explicitly synthetic
stamp may carry ``capture_date=None``.
"""
import hashlib
import os
import urllib.parse
from datetime import date, datetime, timezone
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
        "kind": "synthetic",
        "source": "synthetic Google News RSS shape, hand-written "
                  "for PR 1 (publisher.example / other.example "
                  "items); not a captured payload",
        "capture_date": None,
        "capture_vantage": "none -- synthetic, no fetch made",
        "terms_reading": "none relied on; no real feed content, "
                         "no article body",
    },
}

PROVENANCE_FIELDS = ("kind", "source", "capture_date",
                     "capture_vantage", "terms_reading")


def validate_provenance_stamp(fixture_name, stamp):
    """Refuse a stamp whose contents do not prove provenance.

    Presence is not provenance (Data #382 nit 1): a captured
    fixture with ``capture_date=None`` or a blank terms
    reading must not replay. ``kind`` makes the synthetic
    exception explicit -- only a synthetic stamp may carry
    no capture date, and a synthetic stamp carrying one is
    a contradiction, not a capture.
    """
    def refuse(detail):
        raise AssertionError(
            "fixture %r provenance stamp invalid: %s"
            % (fixture_name, detail))
    if not isinstance(stamp, dict):
        refuse("stamp is not a dict")
    if sorted(stamp) != sorted(PROVENANCE_FIELDS):
        refuse("fields %s, expected exactly %s"
               % (sorted(stamp), sorted(PROVENANCE_FIELDS)))
    kind = stamp["kind"]
    if kind not in ("synthetic", "captured"):
        refuse("kind %r is not 'synthetic' or 'captured'"
               % (kind,))
    for field in ("source", "capture_vantage", "terms_reading"):
        value = stamp[field]
        if not isinstance(value, str) or not value.strip():
            refuse("%s is blank" % field)
    capture_date = stamp["capture_date"]
    if kind == "synthetic":
        if capture_date is not None:
            refuse("synthetic stamp carries capture_date %r; "
                   "a dated fixture is captured and must say so"
                   % (capture_date,))
        return stamp
    if not isinstance(capture_date, str):
        refuse("captured fixture has capture_date %r; a real "
               "capture date is required" % (capture_date,))
    try:
        parsed = date.fromisoformat(capture_date)
    except ValueError:
        refuse("capture_date %r is not an ISO date"
               % (capture_date,))
    if parsed.isoformat() != capture_date:
        refuse("capture_date %r is not YYYY-MM-DD"
               % (capture_date,))
    for field in ("source", "capture_vantage", "terms_reading"):
        if stamp[field].strip().lower().startswith("none"):
            refuse("captured fixture %s reads %r; 'none' is "
                   "only honest for a synthetic fixture"
                   % (field, stamp[field]))
    return stamp


# Obviously-fake config so the real SigV4 client constructs;
# the transport below never leaves the process.
FAKE_ENV = {
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "R2_ACCESS_KEY_ID": "fake-access-key-for-tests",
    "R2_SECRET_ACCESS_KEY": "fake-secret-key-for-tests-only",
}

# Body text shares distinctive tokens with the fixture feed
# titles (earnings/guidance/quarter) so the headline/body
# mismatch guard reads it as the right page, as a real article
# body would.
ARTICLE_BODY = ("<html><body><article><p>"
                + "earnings guidance quarter word " * 20
                + "</p></article></body></html>")


class FakeR2Transport:
    """Stateful in-memory R2 at the transport seam.

    ``now`` is the scenario clock: objects Put carry it as
    LastModified, so pending-age classification in dedupe
    sees the same timeline the scenario drives. Listing
    returns one untruncated page (scenarios stay far below
    the 1000-key page); a prefix matching more keys than
    that fails loud here rather than silently truncating.

    Fidelity (Data #382 nit 3, #386 nit 2): conditional
    writes are honoured -- ``If-None-Match`` / ``If-Match``
    against the stored ETag (content MD5, S3-shaped) refuse
    with 412 and leave the object untouched, so a future
    create-only writer cannot pass here while overwriting
    in R2. Comparison follows S3: ``If-None-Match`` is a
    weak comparison (``W/"x"`` matches ``"x"``) over a
    comma-separated list or ``*``; ``If-Match`` is strong
    (a weak tag never matches) over a list or ``*``. A
    malformed conditional refuses 400 rather than landing.
    HEAD answers existence without a body, absent included.
    DELETE stays S3-
    faithful (204 whether or not the key existed) but the
    outcome is recorded in ``delete_outcomes`` so a scenario
    can tell a real deletion from a no-op. Today's writer
    sends no conditional headers; this pins the seam.
    """

    def __init__(self, now):
        self.now = now
        self.objects = {}  # key -> (body bytes, last_modified)
        self.calls = []    # (method, key-or-prefix), no headers
        self.delete_outcomes = []  # (key, existed) per DELETE
        self.put_failures = {}  # key -> remaining injected 500s

    def fail_next_put(self, key, times=1):
        """Inject a 500 on the next ``times`` PUTs of ``key``.

        Fault injection (step 3): the object is untouched,
        as a server-side Put failure leaves it, so a scenario
        can strand a multi-Put dispatch mid-landing (e.g. log
        landed, report Put failed) and then re-dispatch the
        recovery over the same shared state.
        """
        if not isinstance(times, int) or isinstance(times, bool) \
                or times < 1:
            raise ValueError("times must be a positive int")
        self.put_failures[key] = \
            self.put_failures.get(key, 0) + times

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
        if method in ("GET", "HEAD"):
            if key not in self.objects:
                # HEAD never carries a body, error included
                # (Data #386 nit 2); GET keeps the S3 error.
                return 404, {}, (b"" if method == "HEAD" else
                                 b"<Error><Code>NoSuchKey</Code>"
                                 b"</Error>")
            stored, modified = self.objects[key]
            meta = {"ETag": self._etag(stored),
                    "Content-Length": str(len(stored)),
                    "Last-Modified": modified.astimezone(
                        timezone.utc).strftime(
                            "%a, %d %b %Y %H:%M:%S GMT")}
            return 200, meta, stored if method == "GET" else b""
        if method == "PUT":
            # Conditional refusal first (Data #388 nit, closed
            # in step 4): an injected 500 must not mask or
            # consume a 412/400 refusal -- the refusal is the
            # deterministic answer a conditional writer must
            # see, and the injection stays armed for the next
            # Put that would otherwise land.
            refusal = self._conditional_refusal(key, headers)
            if refusal is not None:
                return refusal
            if self.put_failures.get(key, 0) > 0:
                self.put_failures[key] -= 1
                return 500, {}, (b"<Error><Code>InternalError"
                                 b"</Code></Error>")
            stored = bytes(body or b"")
            self.objects[key] = (stored, self.now)
            return 200, {"ETag": self._etag(stored)}, b""
        if method == "DELETE":
            existed = self.objects.pop(key, None) is not None
            self.delete_outcomes.append((key, existed))
            return 204, {}, b""
        return 405, {}, b""

    @staticmethod
    def _etag(body):
        return '"%s"' % hashlib.md5(body).hexdigest()

    @staticmethod
    def _parse_etag_list(value):
        """ETag list -> [(weak, opaque)] / "*" / None malformed.

        S3 conditional headers carry ``*`` or a comma-
        separated list of entity tags, each ``"opaque"`` or
        weak ``W/"opaque"``. Anything else is malformed and
        must refuse, never silently land as no-match.
        """
        text = str(value).strip()
        if text == "*":
            return "*"
        tags = []
        for token in text.split(","):
            token = token.strip()
            weak = token.startswith("W/")
            if weak:
                token = token[2:]
            if len(token) < 2 or token[0] != '"' \
                    or token[-1] != '"' or '"' in token[1:-1]:
                return None
            tags.append((weak, token))
        return tags or None

    def _conditional_refusal(self, key, headers):
        """412/400 response if a conditional PUT must not land."""
        lowered = {str(name).lower(): value
                   for name, value in (headers or {}).items()}
        exists = key in self.objects
        current = self._etag(self.objects[key][0]) if exists \
            else None
        if_none = lowered.get("if-none-match")
        if if_none is not None:
            tags = self._parse_etag_list(if_none)
            if tags is None:
                return self._malformed_conditional()
            # Weak comparison: W/"x" matches stored "x".
            if exists and (tags == "*" or any(
                    opaque == current for _weak, opaque in tags)):
                return self._precondition_failed()
        if_match = lowered.get("if-match")
        if if_match is not None:
            tags = self._parse_etag_list(if_match)
            if tags is None:
                return self._malformed_conditional()
            # Strong comparison: a weak tag never matches.
            if not exists or not (tags == "*" or any(
                    not weak and opaque == current
                    for weak, opaque in tags)):
                return self._precondition_failed()
        return None

    @staticmethod
    def _malformed_conditional():
        return 400, {}, (b"<Error><Code>InvalidArgument"
                         b"</Code></Error>")

    @staticmethod
    def _precondition_failed():
        return 412, {}, (b"<Error><Code>PreconditionFailed"
                         b"</Code></Error>")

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
        validate_provenance_stamp(
            fixture_name, FIXTURE_PROVENANCE[fixture_name])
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
