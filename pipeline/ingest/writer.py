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
"""
import hashlib
import hmac
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .caps import CapCounter

DEFAULT_BUCKET = "paper-alpaca-data"
STORAGE_CLASS = "STANDARD"
REGION = "auto"
SERVICE = "s3"
DEFAULT_TIMEOUT_SECONDS = 30
KILL_SWITCH_KEY = "control/kill-switch.json"
MAX_KILL_SWITCH_BYTES = 16384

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
    ``body`` is bytes for PUT and None for GET. HTTP error
    statuses are returned, not raised; only transport failures
    raise. Redirects are not followed (a 3xx comes back as a
    status and callers treat it as failure/tripped).
    """

    def __call__(self, method, url, headers, body, timeout):
        request = urllib.request.Request(
            url, data=body, headers=headers, method=method)
        opener = urllib.request.build_opener(_NoRedirectHandler())
        try:
            with opener.open(request, timeout=timeout) as resp:
                return (resp.status, dict(resp.headers.items()),
                        resp.read(65536))
        except urllib.error.HTTPError as exc:
            return (exc.code, dict(exc.headers.items()),
                    exc.read(65536) if exc.fp else b"")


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

    def _signed_headers(self, method, encoded_key, body,
                        extra_headers=None):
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
            "/%s/%s" % (self.bucket, encoded_key),
            "",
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

    def _request(self, method, key, body, extra_headers=None):
        """One signed request; caller reserves caps first."""
        encoded_key = _validate_key(key)
        headers = self._signed_headers(
            method, encoded_key, body or b"", extra_headers)
        url = "https://%s/%s/%s" % (
            self._host, self.bucket, encoded_key)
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


def _config_from_environ(environ):
    environ = os.environ if environ is None else environ
    missing = [name for name in (
        "CLOUDFLARE_ACCOUNT_ID",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
    ) if not isinstance(environ.get(name), str)
        or not environ.get(name).strip()]
    if missing:
        raise WritePathUnavailable(
            "write mode + writes enabled, but R2 configuration is "
            "missing %s; refusing rather than silently dry-running"
            % ", ".join(missing))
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
