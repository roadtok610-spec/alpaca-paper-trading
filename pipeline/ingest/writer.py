"""Writers: null writer by default, real Cloudflare R2 writer gated.

Two independent switches must both be on before a real writer is
constructed: explicit ``mode="write"`` for the run AND the
``PIPELINE_WRITES_ENABLED`` repo variable (passed in as
``writes_enabled``). Either gate off returns :class:`NullWriter`,
which records would-be objects and writes nothing
(``writes_attempted`` is always 0). Both gates on with missing or
invalid R2 configuration fails closed with
:class:`WritePathUnavailable` -- never a silent dry run.

The real writer speaks the R2 S3-compatible API with stdlib only:
one ``PUT https://<account_id>.r2.cloudflarestorage.com/<bucket>/<key>``
per object, SigV4-signed (region ``auto``, service ``s3``), Standard
storage class only (``x-amz-storage-class: STANDARD``, which R2's
S3 API supports on PutObject; Infrequent Access breaks the $0 rule).
No automatic retries: each retry would be another Class A attempt,
so a failed Put raises and the next scheduled tick is the retry.

Caps are reserved before any request (attempts-counting, caps.py):
a cap refusal issues zero requests. ``writes_attempted`` counts
real Put attempts, including ones that fail after reservation.

The same gated client reads the real kill-switch flag
(``control/kill-switch.json``) before an ingest run fetches or
writes: absent flag or explicit ``tripped=false`` is clear;
``tripped=true``, malformed/unreadable flag, HTTP/transport
failure, or missing/invalid configuration is tripped (fail
closed). Either gate off constructs a null guard that reads no
credentials and makes no request.

Building this writer does not enable anything: the repo variable
stays unset and the canary still needs Ben's explicit Phase 3
go-ahead, including the Google terms reading for storing Google
News-derived records in R2 (phase3-canary-switch-runbook.md).

The same gated client also backs :class:`R2Store`, the real
store adapter behind the curation dispatches (headline triage
and body deletion, Primary assignment Dec 24, 2026): signed
GetObject / ListObjectsV2 / DeleteObject over the identical
SigV4/transport/config machinery -- one R2 client, not a second
one. It lives in this module deliberately, so the dormancy
invariants keep holding: R2 credential env names and R2 network
access exist only here. The store satisfies the protocol the
triage/deletion cores already expect (``get_object`` /
``list_page`` / ``delete_object``, delete idempotent-success for
an absent key). Caps are NOT reserved inside the store: callers
reserve before each request on the shared ledger (listing page
= Class A, object read = Class B, deletes free), exactly as
they did against the local-directory store, so nothing is
double-counted. Construction is gated by
:func:`make_r2_store`: either gate off refuses, so a store
object can never exist in a dry-run/disabled dispatch. Which
repo variable feeds ``writes_enabled`` is the caller's surface
decision (ingest: ``PIPELINE_WRITES_ENABLED``; curation:
``CURATION_WRITES_ENABLED``, so the surfaces enable
independently and ingest stays off while curation is on).

The cross-tick dedupe dispatch reads through
:class:`R2ReadOnlyStore` instead (Ben's final call Dec 25,
2026 via Primary #pipeline ts 1798243610.958389, superseding
the earlier read-Worker/dedicated-credential shape): it reuses
the same R2 key pair already on Actions -- no new secret --
but the code surface is list/get only. There is no put/delete
method on the class, and its request helper refuses any
non-GET method before the transport, so no write is reachable
from dedupe code even though the credential itself could
write. Its factory (:func:`make_r2_read_store`) consults no
write-enable variable: the manual workflow_dispatch is the
gate, and missing config fails closed named.
"""
import hashlib
import hmac
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from .caps import CapCounter

DEFAULT_BUCKET = "paper-alpaca-data"
STORAGE_CLASS = "STANDARD"
REGION = "auto"
SERVICE = "s3"
DEFAULT_TIMEOUT_SECONDS = 30
KILL_SWITCH_KEY = "control/kill-switch.json"
MAX_KILL_SWITCH_BYTES = 16384
# Bound on one R2 response body. A normalized batch is written
# under the 50 MB/run cap, a 1,000-key listing page and a
# manifest are far smaller, and bodies are never read back
# through the store (listed/deleted only), so 64 MiB is above
# every legitimate response while still refusing an unbounded
# read. The transport reads one byte past the bound and fails
# closed rather than returning a truncated body a caller could
# mistake for a complete object/listing.
MAX_R2_RESPONSE_BYTES = 64 * 1024 * 1024
LIST_PAGE_KEYS = 1000

_ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")


class WritePathUnavailable(Exception):
    """Both write gates are on but the write path cannot be used.

    Raised for missing/invalid R2 configuration and for unknown
    modes: fail closed, never silently dry-run.
    """


class R2WriteError(Exception):
    """A real R2 Put attempt failed (HTTP or transport).

    ``reason`` is machine-readable (``r2_http_<status>`` or
    ``r2_transport_error``). Messages name the key and status only;
    credentials and the Authorization header never appear here.
    """

    def __init__(self, message, reason="r2_write_failed", status=None):
        super().__init__(message)
        self.reason = reason
        self.status = status


class StoreObjectAbsent(Exception):
    """get_object for a key that is not in the store.

    Defined here (the store adapter's module) and re-exported
    by triage_actions, so local and real stores raise the one
    type the triage/deletion cores catch.
    """


class R2StoreError(Exception):
    """A real R2 store request failed or returned unusable data.

    ``reason`` is machine-readable (``r2_http_<status>``,
    ``r2_transport_error``, ``r2_store_malformed``,
    ``r2_invalid_key`` / ``r2_invalid_prefix``). Messages name
    the key/prefix and status only; credentials and the
    Authorization header never appear here.
    """

    def __init__(self, message, reason="r2_store_failed",
                 status=None):
        super().__init__(message)
        self.reason = reason
        self.status = status


class NullWriter:
    """Records would-be objects; writes nothing anywhere."""

    is_real_r2_writer = False

    def __init__(self, caps=None):
        self.caps = caps or CapCounter()
        self.would_be = []

    @property
    def writes_attempted(self):
        return 0

    def put(self, key, body, content_type=None):
        """Reserve the would-be operation, then record (never write)."""
        if isinstance(body, str):
            body = body.encode("utf-8")
        size = len(body)
        # Reserve-before-request: a cap hit refuses before recording.
        self.caps.reserve(class_a=1, put=1, bytes_=size)
        entry = {"key": key, "size": size, "content_type": content_type}
        self.would_be.append(entry)
        return {"key": key, "size": size, "would_be": True}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: a signed request must not replay elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UrllibR2Transport:
    """Real HTTPS request via urllib; tests substitute a fake.

    Transport contract: ``transport(method, url, headers, body,
    timeout) -> (status, headers_dict, response_body_bytes)``;
    ``body`` is bytes for PUT and None for GET/DELETE. HTTP
    error statuses are returned, not raised; only transport
    failures raise. Redirects are not followed (a 3xx comes
    back as a status and callers treat it as failure/tripped).
    Response bodies are bounded by ``MAX_R2_RESPONSE_BYTES``:
    one byte past the bound raises instead of returning a
    truncated body (fail closed for writer, guard, and store
    alike; the kill-switch guard already treats any transport
    exception as tripped).
    """

    @staticmethod
    def _read_bounded(stream):
        body = stream.read(MAX_R2_RESPONSE_BYTES + 1)
        if len(body) > MAX_R2_RESPONSE_BYTES:
            raise ValueError(
                "R2 response exceeds %d bytes; refusing a "
                "truncated read" % MAX_R2_RESPONSE_BYTES)
        return body

    def __call__(self, method, url, headers, body, timeout):
        request = urllib.request.Request(
            url, data=body, headers=headers, method=method)
        opener = urllib.request.build_opener(_NoRedirectHandler())
        try:
            with opener.open(request, timeout=timeout) as resp:
                return (resp.status, dict(resp.headers.items()),
                        self._read_bounded(resp))
        except urllib.error.HTTPError as exc:
            return (exc.code, dict(exc.headers.items()),
                    self._read_bounded(exc) if exc.fp else b"")


def _validate_account_id(account_id):
    if not isinstance(account_id, str) \
            or not _ACCOUNT_RE.match(account_id):
        raise WritePathUnavailable(
            "CLOUDFLARE_ACCOUNT_ID is missing or not a valid "
            "account id; refusing to construct the R2 writer")
    return account_id


def _validate_bucket(bucket):
    if not isinstance(bucket, str) or not _BUCKET_RE.match(bucket) \
            or ".." in bucket or ".-" in bucket or "-." in bucket:
        raise WritePathUnavailable(
            "R2 bucket name %r is invalid; refusing to construct "
            "the R2 writer" % (bucket,))
    return bucket


def _validate_credential(name, value):
    if not isinstance(value, str) or not value.strip() \
            or any(ord(ch) < 33 or ord(ch) == 127 for ch in value):
        raise WritePathUnavailable(
            "%s is missing or invalid; refusing to construct the "
            "R2 writer" % name)
    return value


def _validate_key(key):
    """Return the URL-encoded path for ``key`` or raise R2WriteError.

    Keys are pipeline-generated (raw/, normalized/, manifests/,
    curated/, bodies/), but the writer is the last line: no leading
    slash, no empty/dot/dot-dot segments, no control characters.
    Segments are percent-encoded; slashes stay slashes.
    """
    if not isinstance(key, str) or not key:
        raise R2WriteError(
            "R2 object key must be a non-empty string, got %r"
            % (key,), reason="r2_invalid_key")
    if key.startswith("/") or key.endswith("/"):
        raise R2WriteError(
            "R2 object key %r must not start or end with '/'"
            % (key,), reason="r2_invalid_key")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise R2WriteError(
            "R2 object key contains control characters",
            reason="r2_invalid_key")
    segments = key.split("/")
    for segment in segments:
        if segment in ("", ".", ".."):
            raise R2WriteError(
                "R2 object key %r has an empty or dot segment"
                % (key,), reason="r2_invalid_key")
    return "/".join(
        urllib.parse.quote(segment, safe="-_.~")
        for segment in segments)


def _validate_prefix(prefix):
    """Return ``prefix`` or raise R2StoreError.

    Listing prefixes are pipeline-generated (``manifests/``,
    ``normalized/...``, ``curated/<date>/<run-id>/``,
    ``bodies/``): non-empty, no leading slash, no empty/dot/
    dot-dot segments except the trailing empty segment of a
    ``.../`` prefix, no control characters. Refused, never
    sanitised into a different prefix (which would list -- and
    for the purge, delete -- a different set of objects).
    """
    if not isinstance(prefix, str) or not prefix:
        raise R2StoreError(
            "R2 list prefix must be a non-empty string, got %r"
            % (prefix,), reason="r2_invalid_prefix")
    if prefix.startswith("/"):
        raise R2StoreError(
            "R2 list prefix %r must not start with '/'"
            % (prefix,), reason="r2_invalid_prefix")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in prefix):
        raise R2StoreError(
            "R2 list prefix contains control characters",
            reason="r2_invalid_prefix")
    segments = prefix.split("/")
    if segments and segments[-1] == "":
        segments = segments[:-1]
    if not segments:
        raise R2StoreError(
            "R2 list prefix %r names no prefix" % (prefix,),
            reason="r2_invalid_prefix")
    for segment in segments:
        if segment in ("", ".", ".."):
            raise R2StoreError(
                "R2 list prefix %r has an empty or dot segment"
                % (prefix,), reason="r2_invalid_prefix")
    return prefix


def _canonical_query(params):
    """SigV4 canonical query string for ``params`` (dict).

    Names/values are URI-encoded with only the unreserved set
    left bare (so a continuation token's ``/``/``+``/``=`` are
    encoded), then sorted by encoded name, per the SigV4 spec.
    The same string goes in the URL, so what is signed is
    exactly what is sent.
    """
    pairs = sorted(
        (urllib.parse.quote(str(name), safe="-_.~"),
         urllib.parse.quote(str(value), safe="-_.~"))
        for name, value in params.items())
    return "&".join("%s=%s" % pair for pair in pairs)


def _hmac(key, message):
    return hmac.new(key, message.encode("utf-8"),
                    hashlib.sha256).digest()


class _R2Client:
    """Shared SigV4/config/transport machinery for gated R2 calls.

    Credentials are held only for signing and never logged,
    returned, or included in errors or ``repr``.
    """

    def __init__(self, account_id, access_key_id, secret_access_key,
                 bucket=DEFAULT_BUCKET, caps=None, transport=None,
                 clock=None, timeout=DEFAULT_TIMEOUT_SECONDS):
        self._account_id = _validate_account_id(account_id)
        self._access_key_id = _validate_credential(
            "R2_ACCESS_KEY_ID", access_key_id)
        self._secret_access_key = _validate_credential(
            "R2_SECRET_ACCESS_KEY", secret_access_key)
        self.bucket = _validate_bucket(bucket)
        if not isinstance(timeout, (int, float)) \
                or isinstance(timeout, bool) or timeout <= 0:
            raise WritePathUnavailable(
                "R2 client timeout must be positive, got %r"
                % (timeout,))
        self.timeout = timeout
        self.caps = caps or CapCounter()
        self._transport = transport or UrllibR2Transport()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    @property
    def _host(self):
        return "%s.r2.cloudflarestorage.com" % self._account_id

    def _now(self):
        now = self._clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)

    def _signed_headers(self, method, encoded_path, body,
                        extra_headers=None, canonical_query=""):
        payload_hash = hashlib.sha256(body).hexdigest()
        now = self._now()
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        headers = {
            "host": self._host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if extra_headers:
            headers.update(extra_headers)
        signed_names = sorted(headers)
        canonical_headers = "".join(
            "%s:%s\n" % (name, headers[name].strip())
            for name in signed_names)
        canonical_request = "\n".join([
            method,
            encoded_path,
            canonical_query,
            canonical_headers,
            ";".join(signed_names),
            payload_hash,
        ])
        scope = "%s/%s/%s/aws4_request" % (
            date_stamp, REGION, SERVICE)
        string_to_sign = "\n".join([
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(
                canonical_request.encode("utf-8")).hexdigest(),
        ])
        signing_key = _hmac(
            _hmac(_hmac(_hmac(
                ("AWS4" + self._secret_access_key).encode("utf-8"),
                date_stamp), REGION), SERVICE),
            "aws4_request")
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"),
            hashlib.sha256).hexdigest()
        headers["Authorization"] = (
            "AWS4-HMAC-SHA256 Credential=%s/%s, "
            "SignedHeaders=%s, Signature=%s"
            % (self._access_key_id, scope,
               ";".join(signed_names), signature))
        return headers

    def _request(self, method, key, body, extra_headers=None,
                 query_params=None):
        """One signed request; caller reserves caps first.

        ``key=None`` is the bucket-level request (ListObjectsV2);
        ``query_params`` are signed in canonical form and sent
        verbatim. With no query params the signed canonical
        request is byte-identical to the original Put/Get form.
        """
        if key is None:
            encoded_path = "/%s" % self.bucket
        else:
            encoded_path = "/%s/%s" % (
                self.bucket, _validate_key(key))
        canonical_query = _canonical_query(query_params) \
            if query_params else ""
        headers = self._signed_headers(
            method, encoded_path, body or b"", extra_headers,
            canonical_query=canonical_query)
        url = "https://%s%s" % (self._host, encoded_path)
        if canonical_query:
            url += "?" + canonical_query
        return self._transport(
            method, url, headers, body, self.timeout)


class R2Writer(_R2Client):
    """Real Cloudflare R2 writer (S3-compatible PutObject).

    Same ``put(key, body, content_type=None)`` interface as
    :class:`NullWriter`. ``transport`` and ``clock`` are test
    seams; production uses :class:`UrllibR2Transport` and UTC now.
    """

    is_real_r2_writer = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._writes_attempted = 0
        self.would_be = []

    def __repr__(self):
        return ("R2Writer(bucket=%r, writes_attempted=%d)"
                % (self.bucket, self._writes_attempted))

    @property
    def writes_attempted(self):
        return self._writes_attempted

    def put(self, key, body, content_type=None):
        """Put one object; reserve caps before any request.

        A cap refusal raises before the transport is touched and
        does not count as a write attempt. Once reserved, the
        attempt counts in ``writes_attempted`` whether it succeeds,
        returns an HTTP error, or fails in transport.
        """
        if isinstance(body, str):
            body = body.encode("utf-8")
        elif isinstance(body, (bytearray, memoryview)):
            body = bytes(body)
        elif not isinstance(body, bytes):
            raise R2WriteError(
                "R2 object body must be str/bytes, got %r"
                % (type(body).__name__,), reason="r2_invalid_body")
        _validate_key(key)
        if content_type is not None and (
                not isinstance(content_type, str)
                or any(ord(ch) < 32 or ord(ch) == 127
                       for ch in content_type)):
            raise R2WriteError(
                "invalid content_type for R2 key %r" % (key,),
                reason="r2_invalid_content_type")
        size = len(body)
        # Reserve-before-request: a cap hit issues zero requests.
        self.caps.reserve(class_a=1, put=1, bytes_=size)
        extra_headers = {
            "content-length": str(size),
            "x-amz-storage-class": STORAGE_CLASS,
        }
        if content_type:
            extra_headers["content-type"] = content_type
        self._writes_attempted += 1
        try:
            status, resp_headers, _resp_body = self._request(
                "PUT", key, body, extra_headers)
        except Exception as exc:
            # Name the failure class only: transport exception text
            # could echo request material, so it is not propagated.
            raise R2WriteError(
                "R2 Put %r failed in transport (%s)"
                % (key, type(exc).__name__),
                reason="r2_transport_error") from None
        if not isinstance(status, int) or isinstance(status, bool):
            raise R2WriteError(
                "R2 Put %r returned a non-integer status %r"
                % (key, status), reason="r2_transport_error")
        if status < 200 or status >= 300:
            raise R2WriteError(
                "R2 Put %r returned HTTP %d" % (key, status),
                reason="r2_http_%d" % status, status=status)
        etag = None
        if isinstance(resp_headers, dict):
            for name, value in resp_headers.items():
                if isinstance(name, str) \
                        and name.lower() == "etag" \
                        and isinstance(value, str):
                    etag = value
                    break
        return {
            "key": key,
            "size": size,
            "would_be": False,
            "status": status,
            "etag": etag,
            "storage_class": STORAGE_CLASS,
        }


class NullKillSwitchGuard:
    """Either gate off: clear, no credentials read, no request."""

    is_real_r2_guard = False

    def __init__(self, caps=None):
        self.caps = caps or CapCounter()
        self.read_attempts = 0

    def kill_switch_tripped(self):
        return False


class _UnavailableKillSwitchGuard:
    """Both gates on but config unusable: tripped, no request."""

    is_real_r2_guard = False

    def __init__(self, caps=None):
        self.caps = caps or CapCounter()
        self.read_attempts = 0

    def kill_switch_tripped(self):
        return True


class R2KillSwitchGuard(_R2Client):
    """Real kill-switch flag read (one signed GET, Class B).

    Semantics mirror mock_r2, tightened to explicit
    booleans: 404/NoSuchKey (flag absent) or a JSON object with
    ``tripped`` exactly False is clear; ``tripped`` exactly True,
    malformed/non-object JSON, missing/non-bool ``tripped``, an
    oversized body, any other HTTP status, or a transport
    failure is tripped. Cap/counter refusal propagates before
    any request so the run fails closed with its named reason.
    No retries, no redirects (transport), bounded timeout/body.
    """

    is_real_r2_guard = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.read_attempts = 0

    def __repr__(self):
        return ("R2KillSwitchGuard(bucket=%r, read_attempts=%d)"
                % (self.bucket, self.read_attempts))

    def kill_switch_tripped(self):
        # Reserve-before-request: refusal issues zero requests.
        self.caps.reserve(class_b=1)
        self.read_attempts += 1
        try:
            status, _headers, body = self._request(
                "GET", KILL_SWITCH_KEY, None)
        except Exception:
            # Transport exception text could echo request
            # material; unreadable means tripped, details dropped.
            return True
        if not isinstance(status, int) or isinstance(status, bool):
            return True
        if status == 404:
            return False
        if status != 200:
            return True
        if isinstance(body, (bytearray, memoryview)):
            body = bytes(body)
        if not isinstance(body, bytes) \
                or len(body) > MAX_KILL_SWITCH_BYTES:
            return True
        try:
            state = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return True
        if not isinstance(state, dict):
            return True
        tripped = state.get("tripped")
        if not isinstance(tripped, bool):
            return True
        return tripped


def _config_from_environ(environ, missing_message=None):
    environ = os.environ if environ is None else environ
    missing = [name for name in (
        "CLOUDFLARE_ACCOUNT_ID",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
    ) if not isinstance(environ.get(name), str)
        or not environ.get(name).strip()]
    if missing:
        raise WritePathUnavailable(
            (missing_message or
             "write mode + writes enabled, but R2 configuration "
             "is missing %s; refusing rather than silently "
             "dry-running") % ", ".join(missing))
    return {
        "account_id": environ["CLOUDFLARE_ACCOUNT_ID"].strip(),
        "access_key_id": environ["R2_ACCESS_KEY_ID"].strip(),
        "secret_access_key":
            environ["R2_SECRET_ACCESS_KEY"].strip(),
        "bucket": DEFAULT_BUCKET,
    }


def _check_mode(mode):
    if mode not in ("dry-run", "write"):
        raise WritePathUnavailable(
            "unknown writer mode %r; refusing rather than guessing "
            "at the write boundary" % (mode,))


def make_writer(mode, writes_enabled, caps=None, environ=None,
                transport=None, clock=None):
    """Return the writer for this run's two-gate configuration.

    Either gate off (``mode != "write"`` or ``writes_enabled``
    falsy) returns the null writer and reads no credentials.
    Both gates on constructs the real R2 writer from the
    environment (``CLOUDFLARE_ACCOUNT_ID``, ``R2_ACCESS_KEY_ID``,
    ``R2_SECRET_ACCESS_KEY``); missing/invalid config fails
    closed. ``environ``/``transport``/``clock`` are test seams.
    """
    _check_mode(mode)
    if mode != "write" or not writes_enabled:
        return NullWriter(caps=caps)
    return R2Writer(
        caps=caps, transport=transport, clock=clock,
        **_config_from_environ(environ))


def make_kill_switch_guard(mode, writes_enabled, caps=None,
                           environ=None, transport=None,
                           clock=None):
    """Return the kill-switch guard for the two-gate state.

    Either gate off returns the null guard and reads no
    credentials. Both gates on returns the real R2 guard;
    missing/invalid configuration returns an unavailable guard
    that reads tripped (fail closed) and makes no request.
    Unknown modes fail closed like the writer factory.
    """
    _check_mode(mode)
    if mode != "write" or not writes_enabled:
        return NullKillSwitchGuard(caps=caps)
    try:
        return R2KillSwitchGuard(
            caps=caps, transport=transport, clock=clock,
            **_config_from_environ(environ))
    except WritePathUnavailable:
        return _UnavailableKillSwitchGuard(caps=caps)


def _local_name(tag):
    """XML element local name, namespace-agnostic."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child_text(element, name):
    for child in element:
        if _local_name(child.tag) == name:
            return child.text
    return None


class _R2ReadStore(_R2Client):
    """Shared Get/List half of the real Cloudflare R2 store.

    The read protocol the dedupe/triage/deletion cores expect:

    - ``get_object(key) -> bytes``; an absent key (404) raises
      :class:`StoreObjectAbsent`, any other failure raises
      :class:`R2StoreError` -- a missing manifest/batch/record
      is loud, never an empty guess.
    - ``list_page(prefix, continuation_token=None) ->
      {"objects": [{"key", "size"?, "last_modified"?}],
       "continuation_token": str | None}`` via ListObjectsV2
      (``max-keys=1000``). A truncated page without a
      continuation token, a token on an untruncated page, a
      key outside the prefix, or unparseable XML all fail
      loud: a listing that cannot prove completeness must
      never be presented as complete (the purge deletes from
      its snapshot). ``last_modified`` is an aware datetime
      when R2 reports a parseable one, else omitted (the TTL
      core keeps and flags such bodies, never guesses).
    Write methods live only on :class:`R2Store` below;
    :class:`R2ReadOnlyStore` inherits this class unchanged, so
    it has no put/delete method at all.

    Caps are the caller's ledger (see module docstring): this
    class reserves nothing, so reserve-before-request stays in
    exactly one place per operation. No retries: each retry
    would be another billed attempt; a failed dispatch is
    re-dispatched by Data. ``transport``/``clock`` are test
    seams; production uses :class:`UrllibR2Transport`.
    """

    # Methods this surface may issue. The read-only subclass
    # keeps GET only; R2Store widens it for put/delete. The
    # check runs before signing/transport, so a refused
    # method costs zero requests.
    _ALLOWED_METHODS = frozenset({"GET"})

    def __repr__(self):
        return "%s(bucket=%r)" % (type(self).__name__, self.bucket)

    def _call(self, method, key, query_params=None, body=None,
              extra_headers=None):
        """One signed store request; returns (status, body)."""
        if method not in self._ALLOWED_METHODS:
            raise R2StoreError(
                "R2 %s %r refused: this store surface allows "
                "only %s" % (method, key,
                             "/".join(sorted(
                                 self._ALLOWED_METHODS))),
                reason="r2_method_not_allowed")
        try:
            status, _headers, body = self._request(
                method, key, body, extra_headers=extra_headers,
                query_params=query_params)
        except R2StoreError:
            raise
        except R2WriteError as exc:
            # Key validation shares the writer's checker; the
            # store surface reports it in store terms.
            raise R2StoreError(str(exc), reason=exc.reason) \
                from None
        except Exception as exc:
            # Name the failure class only: transport exception
            # text could echo request material.
            raise R2StoreError(
                "R2 %s %r failed in transport (%s)"
                % (method, key, type(exc).__name__),
                reason="r2_transport_error") from None
        if not isinstance(status, int) or isinstance(status, bool):
            raise R2StoreError(
                "R2 %s %r returned a non-integer status %r"
                % (method, key, status),
                reason="r2_transport_error")
        if isinstance(body, (bytearray, memoryview)):
            body = bytes(body)
        if body is None:
            body = b""
        if not isinstance(body, bytes):
            raise R2StoreError(
                "R2 %s %r returned a non-bytes body"
                % (method, key), reason="r2_store_malformed")
        if len(body) > MAX_R2_RESPONSE_BYTES:
            raise R2StoreError(
                "R2 %s %r response exceeds %d bytes; refusing "
                "a possibly truncated body"
                % (method, key, MAX_R2_RESPONSE_BYTES),
                reason="r2_store_malformed")
        return status, body

    def get_object_with_etag(self, key):
        try:
            status, headers, body = self._request(
                "GET", key, None)
        except Exception as exc:
            raise R2StoreError(
                "R2 Get %r failed in transport (%s)"
                % (key, type(exc).__name__),
                reason="r2_transport_error") from None
        if status == 404:
            raise StoreObjectAbsent(key)
        if status != 200:
            raise R2StoreError(
                "R2 Get %r returned HTTP %d" % (key, status),
                reason="r2_http_%d" % status, status=status)
        etag = None
        if isinstance(headers, dict):
            for n, v in headers.items():
                if isinstance(n, str) and n.lower() == "etag":
                    etag = v
        return (body if isinstance(body, bytes) else b""), etag

    def get_object(self, key):
        status, body = self._call("GET", key)
        if status == 404:
            raise StoreObjectAbsent(key)
        if status != 200:
            raise R2StoreError(
                "R2 Get %r returned HTTP %d" % (key, status),
                reason="r2_http_%d" % status, status=status)
        return body

    def list_page(self, prefix, continuation_token=None):
        _validate_prefix(prefix)
        if continuation_token is not None and (
                not isinstance(continuation_token, str)
                or not continuation_token
                or any(ord(ch) < 32 or ord(ch) == 127
                       for ch in continuation_token)):
            raise R2StoreError(
                "continuation token for prefix %r is not usable"
                % (prefix,), reason="r2_invalid_prefix")
        params = {
            "list-type": "2",
            "max-keys": str(LIST_PAGE_KEYS),
            "prefix": prefix,
        }
        if continuation_token:
            params["continuation-token"] = continuation_token
        status, body = self._call("GET", None, query_params=params)
        if status != 200:
            raise R2StoreError(
                "R2 List %r returned HTTP %d" % (prefix, status),
                reason="r2_http_%d" % status, status=status)
        return self._parse_list_page(prefix, body)

    @staticmethod
    def _parse_list_page(prefix, body):
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise R2StoreError(
                "R2 List %r returned unparseable XML (%s); "
                "completeness cannot be proven"
                % (prefix, type(exc).__name__),
                reason="r2_store_malformed") from None
        if _local_name(root.tag) != "ListBucketResult":
            raise R2StoreError(
                "R2 List %r returned %r, not a ListBucketResult; "
                "completeness cannot be proven"
                % (prefix, _local_name(root.tag)),
                reason="r2_store_malformed")
        truncated_text = _child_text(root, "IsTruncated")
        if truncated_text not in ("true", "false"):
            raise R2StoreError(
                "R2 List %r IsTruncated is %r, not true/false; "
                "completeness cannot be proven"
                % (prefix, truncated_text),
                reason="r2_store_malformed")
        truncated = truncated_text == "true"
        token = _child_text(root, "NextContinuationToken")
        if truncated and not token:
            raise R2StoreError(
                "R2 List %r is truncated with no continuation "
                "token; completeness cannot be proven"
                % (prefix,), reason="r2_store_malformed")
        if not truncated and token:
            raise R2StoreError(
                "R2 List %r carries a continuation token on an "
                "untruncated page; refusing an ambiguous "
                "listing" % (prefix,),
                reason="r2_store_malformed")
        objects = []
        for contents in root:
            if _local_name(contents.tag) != "Contents":
                continue
            key = _child_text(contents, "Key")
            if not isinstance(key, str) \
                    or not key.startswith(prefix):
                raise R2StoreError(
                    "R2 List %r contains key %r outside the "
                    "prefix; refusing to act on it"
                    % (prefix, key), reason="r2_store_malformed")
            obj = {"key": key}
            size_text = _child_text(contents, "Size")
            if size_text is not None:
                try:
                    size = int(size_text)
                except ValueError:
                    size = -1
                if size < 0:
                    raise R2StoreError(
                        "R2 List %r key %r has unusable Size %r"
                        % (prefix, key, size_text),
                        reason="r2_store_malformed")
                obj["size"] = size
            modified_text = _child_text(contents, "LastModified")
            if modified_text:
                try:
                    modified = datetime.fromisoformat(
                        modified_text.replace("Z", "+00:00"))
                except ValueError:
                    modified = None
                if modified is not None \
                        and modified.tzinfo is not None:
                    obj["last_modified"] = modified
            objects.append(obj)
        return {
            "objects": objects,
            "continuation_token": token if truncated else None,
        }

class R2ReadOnlyStore(_R2ReadStore):
    """List/get-only R2 store for the dedupe dispatch.

    Ben's final call Dec 25, 2026 (Primary #pipeline
    ts 1798243610.958389): dedupe enumeration reuses the
    existing ``R2_ACCESS_KEY_ID`` / ``R2_SECRET_ACCESS_KEY``
    pair already on Actions -- Object Read & Write on the
    bucket, so reads are included; no new secret, no
    READ_TOKEN in Actions, no dedicated token. The blast
    radius is contained in code instead of in the credential:
    this class exposes ``get_object``/``list_page`` only, has
    no put/delete method, and the inherited request helper
    refuses non-GET methods before the transport. Tests pin
    all three.
    """

    is_real_r2_read_store = True


class R2Store(_R2ReadStore):
    """Real Cloudflare R2 store (S3-compatible Get/List/Put/Delete).

    Adds the write half for the gated curation dispatches:
    ``put_object`` (move-on-reject copy) and
    ``delete_object`` -- S3/R2 DeleteObject is
    idempotent-success for an absent key (204 either way),
    which is the pinned contract; absence is proven by the
    caller's verification listing, never inferred here. Any
    non-2xx raises. Construction stays gated by
    :func:`make_r2_store` (mode=write + surface variable).
    """

    is_real_r2_store = True
    _ALLOWED_METHODS = frozenset({"GET", "PUT", "DELETE"})

    def put_object(self, key, body):
        """Put one object (move-on-reject copy, layout ruling
        Dec 25, 2026). Caps are the caller's ledger, reserved
        before this call, exactly like get/list/delete here."""
        if isinstance(body, str):
            body = body.encode("utf-8")
        elif isinstance(body, (bytearray, memoryview)):
            body = bytes(body)
        elif not isinstance(body, bytes):
            raise R2StoreError(
                "R2 object body must be str/bytes, got %r"
                % (type(body).__name__,), reason="r2_invalid_body")
        status, _body = self._call(
            "PUT", key, body=body,
            extra_headers={"content-length": str(len(body)),
                           "x-amz-storage-class": STORAGE_CLASS})
        if status < 200 or status >= 300:
            raise R2StoreError(
                "R2 Put %r returned HTTP %d" % (key, status),
                reason="r2_http_%d" % status, status=status)
        return {"key": key, "size": len(body)}

    def put_object_if_match(self, key, body, etag):
        """Etag-gated put: If-Match when etag known, else
        If-None-Match * (create-only). 412 = concurrent edit."""
        if isinstance(body, str):
            body = body.encode("utf-8")
        headers = {"content-length": str(len(body)),
                   "x-amz-storage-class": STORAGE_CLASS}
        if etag:
            headers["if-match"] = etag
        else:
            headers["if-none-match"] = "*"
        status, _b = self._call("PUT", key, body=body,
                                extra_headers=headers)
        if status == 412:
            raise R2StoreError(
                "R2 Put %r etag conflict (concurrent edit)"
                % key, reason="r2_etag_conflict", status=412)
        if status < 200 or status >= 300:
            raise R2StoreError(
                "R2 Put %r returned HTTP %d" % (key, status),
                reason="r2_http_%d" % status, status=status)
        return {"key": key, "size": len(body)}

    def delete_object(self, key):
        status, _body = self._call("DELETE", key)
        if status < 200 or status >= 300:
            raise R2StoreError(
                "R2 Delete %r returned HTTP %d" % (key, status),
                reason="r2_http_%d" % status, status=status)
        return {"key": key, "deleted": True}


def make_r2_store(mode, writes_enabled, caps=None, environ=None,
                  transport=None, clock=None):
    """Return the real R2 store for a two-gate curation run.

    Unlike the writer factory there is no null store: reading
    a manifest or listing bodies cannot be faked by recording
    would-be operations, so either gate off raises
    :class:`WritePathUnavailable` and the caller fails closed
    (the dispatch CLIs map gates-off to their named dormant
    reasons before constructing anything; this factory is the
    backstop). Both gates on with missing/invalid config also
    fails closed. ``caps`` is accepted for symmetry with the
    writer/guard factories and shared-ledger call sites; the
    store itself reserves nothing (callers reserve).
    """
    _check_mode(mode)
    if mode != "write" or not writes_enabled:
        raise WritePathUnavailable(
            "real R2 store requires mode=write and the surface "
            "enable variable; refusing to construct it with a "
            "gate off")
    return R2Store(
        caps=caps, transport=transport, clock=clock,
        **_config_from_environ(environ))


def make_r2_read_store(environ=None, transport=None, clock=None):
    """Return the list/get-only R2 store for dedupe reads.

    No mode/writes gate: dedupe never writes, so neither
    write-enable variable is consulted -- the manual
    workflow_dispatch that maps the existing R2 secrets into
    this job (and no other) is the gate, per Ben's final call
    Dec 25, 2026 (Primary #pipeline ts 1798243610.958389).
    Missing/invalid config fails closed with
    :class:`WritePathUnavailable` naming the missing env
    vars; the dedupe CLI maps that to its named
    ``read_surface_unavailable`` report. ``environ`` /
    ``transport`` / ``clock`` are test seams.
    """
    return R2ReadOnlyStore(
        transport=transport, clock=clock,
        **_config_from_environ(
            environ,
            missing_message=(
                "dedupe read dispatch, but R2 configuration "
                "is missing %s; refusing rather than guessing "
                "an empty enumeration")))
