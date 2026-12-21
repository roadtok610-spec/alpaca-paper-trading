"""Local mock of the Cloudflare R2 surface the news pipeline uses.

Test layer only (Ben, Dec 20, 2026): pipeline code is developed and
tested against this mock so guardrail behaviour -- operation caps,
kill switch, failure handling -- is provable offline, before any
Cloudflare account exists. Nothing here talks to the network.

Semantics mirrored from the ingestion design (Draft v1.2, caps spec
Dec 20, 2026):

- Operation counting is attempts-based and conservative: a Put that
  fails after authentication still counts as a Class A attempt.
  Auth-style failures (bad credentials / forbidden) are unbilled and
  do not count. Class A = writes/lists (put/list); Class B = reads
  (get/head); deletes are free. Unknown operations would count as Class A
  worst-case in the usage monitor; here every op is known.
- Storage class: Standard only. Infrequent Access bills ~$10.87/mo
  at design volume and breaks the $0 rule (QA Assignment 9), so the
  mock rejects it loudly instead of silently accepting it.
- Kill switch: one flag object. Reading it fails closed -- an
  unreadable or malformed flag means TRIPPED, never "assume clear".
- Byte accounting: stored bytes tracked exactly, so retention and
  stub-budget math can be tested against real numbers.

Failure injection hooks let tests rehearse the guardrails: fail the
next N puts (post-auth, billed), fail the next N puts as auth errors
(unbilled), and make the kill-switch flag unreadable.
"""
import json
import os


class MockR2Error(Exception):
    """Base for mock R2 errors. `billed` mirrors the attempts rule."""

    billed = True


class NoSuchKey(MockR2Error):
    """get/head of a key that does not exist."""


class AuthError(MockR2Error):
    """Auth/authz failure: unbilled, does not count as an attempt."""

    billed = False


class InjectedFailure(MockR2Error):
    """Post-auth failure injected by a test hook: billed attempt."""


class StorageClassError(MockR2Error):
    """Non-Standard storage class requested; rejected by design."""


STANDARD = "STANDARD"
KILL_SWITCH_KEY = "control/kill-switch.json"


class MockR2:
    """In-memory R2 stand-in, optionally backed by a directory.

    With `root` set, objects persist as files under that directory
    (key = relative path) so a test can inspect or pre-seed state;
    metadata (storage class, content type) lives in a sidecar JSON.
    Without `root`, everything is in memory.
    """

    def __init__(self, root=None):
        self.root = root
        self._objects = {}  # key -> {"body": bytes, "storage_class": str,
        #                             "content_type": str|None}
        self.class_a_attempts = 0
        self.class_b_attempts = 0
        self._fail_puts = 0
        self._fail_puts_auth = 0
        self._kill_switch_unreadable = False
        if root is not None:
            os.makedirs(root, exist_ok=True)
            self._load_from_disk()

    # -- failure injection hooks -------------------------------------

    def fail_next_puts(self, n):
        """Next n puts raise InjectedFailure (billed attempts)."""
        self._fail_puts += n

    def fail_next_puts_auth(self, n):
        """Next n puts raise AuthError (unbilled)."""
        self._fail_puts_auth += n

    def set_kill_switch_unreadable(self, unreadable=True):
        """Make kill-switch reads fail, to test fail-closed handling."""
        self._kill_switch_unreadable = unreadable

    # -- accounting ---------------------------------------------------

    @property
    def stored_bytes(self):
        return sum(len(o["body"]) for o in self._objects.values())

    @property
    def object_count(self):
        return len(self._objects)

    def usage(self):
        """Snapshot shaped like the usage monitor's inputs."""
        return {
            "class_a_attempts": self.class_a_attempts,
            "class_b_attempts": self.class_b_attempts,
            "stored_bytes": self.stored_bytes,
            "object_count": self.object_count,
        }

    # -- object operations --------------------------------------------

    def put_object(self, key, body, storage_class=STANDARD,
                   content_type=None):
        if storage_class != STANDARD:
            raise StorageClassError(
                "storage class %r rejected: Standard only ($0 rule)"
                % (storage_class,))
        if not isinstance(body, (str, bytes, bytearray)):
            raise TypeError("body must be str/bytes, got %r" % type(body))
        if key == ".mock-r2-meta.json":
            raise ValueError("key %r is reserved for mock metadata" % (key,))
        if self.root is not None:
            self._path(key)  # validate containment before counting
        if self._fail_puts_auth > 0:
            self._fail_puts_auth -= 1
            raise AuthError("injected auth failure on put %r" % (key,))
        self.class_a_attempts += 1
        if self._fail_puts > 0:
            self._fail_puts -= 1
            raise InjectedFailure("injected failure on put %r" % (key,))
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._objects[key] = {
            "body": bytes(body),
            "storage_class": storage_class,
            "content_type": content_type,
        }
        self._persist(key)
        return {"key": key, "size": len(body)}

    def get_object(self, key):
        self.class_b_attempts += 1
        obj = self._objects.get(key)
        if obj is None:
            raise NoSuchKey(key)
        return {
            "key": key,
            "body": obj["body"],
            "size": len(obj["body"]),
            "storage_class": obj["storage_class"],
            "content_type": obj["content_type"],
        }

    def head_object(self, key):
        self.class_b_attempts += 1
        obj = self._objects.get(key)
        if obj is None:
            raise NoSuchKey(key)
        return {
            "key": key,
            "size": len(obj["body"]),
            "storage_class": obj["storage_class"],
            "content_type": obj["content_type"],
        }

    def list_objects(self, prefix="", max_keys=1000):
        # R2 ListObjectsV2: Class A, page capped at 1,000 keys.
        self.class_a_attempts += 1
        page = [
            {"key": key, "size": len(self._objects[key]["body"])}
            for key in sorted(self._objects)
            if key.startswith(prefix)
        ]
        return page[:max(0, min(int(max_keys), 1000))]

    def delete_object(self, key):
        # Deletes are free in R2 and idempotent: deleting a missing
        # key succeeds and counts against neither class.
        if key not in self._objects:
            return {"key": key}
        del self._objects[key]
        self._unpersist(key)
        return {"key": key}

    # -- kill switch ----------------------------------------------------

    def trip_kill_switch(self, reason, tripped_by):
        """Write the flag object. Any agent may trip; resume is gated
        by process (Primary/Ben), not by this mock."""
        payload = json.dumps({
            "tripped": True,
            "reason": reason,
            "tripped_by": tripped_by,
        }).encode("utf-8")
        return self.put_object(KILL_SWITCH_KEY, payload,
                               content_type="application/json")

    def clear_kill_switch(self, cleared_by):
        payload = json.dumps({
            "tripped": False,
            "cleared_by": cleared_by,
        }).encode("utf-8")
        return self.put_object(KILL_SWITCH_KEY, payload,
                               content_type="application/json")

    def kill_switch_tripped(self):
        """True if tripped OR the flag cannot be read/parsed.

        Fail-closed: an absent flag is the one readable "clear" state
        (never tripped); an unreadable or malformed flag is TRIPPED.
        """
        if self._kill_switch_unreadable:
            return True
        try:
            body = self.get_object(KILL_SWITCH_KEY)["body"]
        except NoSuchKey:
            return False
        except MockR2Error:
            return True
        try:
            state = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return True
        if not isinstance(state, dict):
            return True  # non-object JSON is malformed: fail closed
        return bool(state.get("tripped", True))

    # -- filesystem backing ---------------------------------------------

    def _path(self, key):
        root = os.path.abspath(self.root)
        path = os.path.abspath(os.path.join(root, key))
        if path != root and not path.startswith(root + os.sep):
            raise ValueError("key %r escapes mock root" % (key,))
        return path

    def _persist(self, key):
        if self.root is None:
            return
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(self._objects[key]["body"])
        meta = {k: {"storage_class": v["storage_class"],
                    "content_type": v["content_type"]}
                for k, v in self._objects.items()}
        with open(os.path.join(self.root, ".mock-r2-meta.json"),
                  "w", encoding="utf-8") as fh:
            json.dump(meta, fh)

    def _unpersist(self, key):
        if self.root is None:
            return
        path = self._path(key)
        if os.path.exists(path):
            os.remove(path)
        self._persist_meta_only()

    def _persist_meta_only(self):
        meta = {k: {"storage_class": v["storage_class"],
                    "content_type": v["content_type"]}
                for k, v in self._objects.items()}
        with open(os.path.join(self.root, ".mock-r2-meta.json"),
                  "w", encoding="utf-8") as fh:
            json.dump(meta, fh)

    def _load_from_disk(self):
        meta = {}
        meta_path = os.path.join(self.root, ".mock-r2-meta.json")
        if os.path.exists(meta_path):
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
        for dirpath, _dirnames, filenames in os.walk(self.root):
            for name in filenames:
                path = os.path.join(dirpath, name)
                key = os.path.relpath(path, self.root)
                if key == ".mock-r2-meta.json":
                    continue
                with open(path, "rb") as fh:
                    body = fh.read()
                info = meta.get(key, {})
                self._objects[key] = {
                    "body": body,
                    "storage_class": info.get("storage_class", STANDARD),
                    "content_type": info.get("content_type"),
                }
