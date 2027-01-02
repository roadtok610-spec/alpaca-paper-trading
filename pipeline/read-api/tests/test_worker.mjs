// Offline tests for worker.js against a mock R2 bucket.
// Run: node pipeline/read-api/tests/test_worker.mjs
import assert from "node:assert";
import { handle } from "../worker.js";

const store = new Map([
  ["normalized/2026-12-21/brief.json", { body: '{"ok":true}', etag: "abc", size: 11, httpMetadata: { contentType: "application/json" } }],
  ["manifests/2026-12-21T1400.json", { body: '{"run":1}', etag: "m1", size: 9, httpMetadata: {} }],
  ["manifests/2026-12-21T1500.json", { body: '{"run":2}', etag: "m2", size: 9, httpMetadata: {} }],
  ["bodies/2026-12-24/abc123.txt", { body: "article_id: abc123\n---\nbody text", etag: "b1", size: 31, httpMetadata: { contentType: "text/plain" } }],
  ["curated-index/triage-reports/2026-12-25/run-1.json", { body: '{"schema":"triage-report/v1"}', etag: "t1", size: 29, httpMetadata: { contentType: "application/json" } }],
  ["curated-index/2026-12-25.json", { body: '{"schema":"decision-index/v1"}', etag: "i1", size: 31, httpMetadata: { contentType: "application/json" } }],
  ["secret/keys.txt", { body: "nope", etag: "s", size: 4, httpMetadata: {} }],
]);

const BUCKET = {
  async get(key, opts) {
    const o = store.get(key);
    if (!o) return null;
    if (opts && opts.onlyIf && opts.onlyIf.etagDoesNotMatch === o.etag) {
      return { ...o, body: undefined };
    }
    let body = o.body;
    if (opts && opts.range) {
      const { offset, length } = opts.range;
      body = o.body.slice(offset, length === undefined ? undefined : offset + length);
    }
    return { ...o, body };
  },
  async head(key) {
    return store.get(key) || null;
  },
  async put(key, body, opts) {
    // R2 conditional put: failed precondition returns null, stores nothing.
    // Check-and-set is synchronous here, mirroring R2's atomicity.
    const cond = opts && opts.onlyIf && opts.onlyIf.etagDoesNotMatch;
    if (cond !== undefined) {
      const existing = store.get(key);
      if (existing && (cond === "*" || cond === existing.etag)) return null;
    }
    const text = typeof body === "string" ? body : new TextDecoder().decode(body);
    const etag = `etag-${store.size + 1}`;
    store.set(key, {
      body: text, etag, size: text.length,
      httpMetadata: (opts && opts.httpMetadata) || {},
    });
    return { key, etag, size: text.length };
  },
  async delete(key) {
    store.delete(key);
  },
  async list({ prefix, limit, cursor }) {
    if (cursor === "bogus") throw new Error("invalid cursor");
    const all = [...store.entries()]
      .filter(([k]) => k.startsWith(prefix))
      .sort(([a], [b]) => (a < b ? -1 : 1));
    const start = cursor ? Number(cursor) : 0;
    const objects = all
      .slice(start, start + limit)
      .map(([key, o]) => ({ key, size: o.size, etag: o.etag, uploaded: new Date(0) }));
    const truncated = start + limit < all.length;
    return { objects, truncated, cursor: truncated ? String(start + limit) : undefined };
  },
};

const env = { BUCKET, READ_TOKEN: "test-token", WRITE_TOKEN: "write-token" };
const auth = { authorization: "Bearer test-token" };
const req = (path, init = {}) =>
  new Request(`https://example.workers.dev${path}`, init);

let r = await handle(req("/v1/health"), env);
assert.equal(r.status, 200, "health unauthenticated");

r = await handle(req("/v1/list?prefix=normalized/"), env);
assert.equal(r.status, 401, "no token -> 401");

r = await handle(req("/v1/list?prefix=normalized/", { headers: { authorization: "Bearer wrong" } }), env);
assert.equal(r.status, 401, "bad token -> 401");

r = await handle(req("/v1/objects/secret%2Fkeys.txt", { headers: auth }), env);
assert.equal(r.status, 403, "non-allowlisted prefix -> 403");

r = await handle(req("/v1/objects/normalized%2F..%2Fsecret%2Fkeys.txt", { headers: auth }), env);
assert.equal(r.status, 403, "traversal -> 403");

r = await handle(req("/v1/objects/normalized%2F2026-12-21%2Fbrief.json", { headers: auth }), env);
assert.equal(r.status, 200);
assert.equal(await r.text(), '{"ok":true}');
assert.equal(r.headers.get("etag"), '"abc"');

r = await handle(req("/v1/objects/normalized%2F2026-12-21%2Fbrief.json",
  { headers: { ...auth, "if-none-match": '"abc"' } }), env);
assert.equal(r.status, 304, "ETag match -> 304");

r = await handle(req("/v1/objects/normalized%2F2026-12-21%2Fbrief.json",
  { headers: { ...auth, range: "bytes=0-3" } }), env);
assert.equal(r.status, 206);
assert.equal(await r.text(), '{"ok');

r = await handle(req("/v1/objects/normalized%2Fnope.json", { headers: auth }), env);
assert.equal(r.status, 404);

r = await handle(req("/v1/list?prefix=manifests/", { headers: auth }), env);
assert.equal(r.status, 200);
const page = await r.json();
assert.equal(page.keys.length, 2);
assert.equal(page.next_cursor, null);

r = await handle(req("/v1/list", { headers: auth }), env);
assert.equal(r.status, 400, "missing prefix -> 400");

r = await handle(req("/v1/manifests/latest", { headers: auth }), env);
assert.equal(r.status, 200);
assert.equal(r.headers.get("x-manifest-key"), "manifests/2026-12-21T1500.json");
assert.equal(await r.text(), '{"run":2}');

r = await handle(req("/v1/objects/normalized%2Fx.json", { method: "PUT", headers: auth }), env);
assert.equal(r.status, 405, "write method -> 405");

// Range header correctness (Data BLOCK #1)
r = await handle(req("/v1/objects/normalized%2F2026-12-21%2Fbrief.json",
  { headers: { ...auth, range: "bytes=0-3" } }), env);
assert.equal(r.headers.get("content-range"), "bytes 0-3/11");
r = await handle(req("/v1/objects/normalized%2F2026-12-21%2Fbrief.json",
  { headers: { ...auth, range: "bytes=100-200" } }), env);
assert.equal(r.status, 416, "beyond-EOF range -> 416");
assert.equal(r.headers.get("content-range"), "bytes */11");
r = await handle(req("/v1/objects/normalized%2F2026-12-21%2Fbrief.json",
  { headers: { ...auth, range: "bytes=9-999" } }), env);
assert.equal(r.status, 206);
assert.equal(r.headers.get("content-range"), "bytes 9-10/11", "range end clamped");

// If-None-Match variants (weak/list/star, HEAD)
for (const inm of ['W/"abc"', '"zz", "abc"', "*"]) {
  r = await handle(req("/v1/objects/normalized%2F2026-12-21%2Fbrief.json",
    { headers: { ...auth, "if-none-match": inm } }), env);
  assert.equal(r.status, 304, `If-None-Match ${inm} -> 304`);
}
r = await handle(req("/v1/objects/normalized%2F2026-12-21%2Fbrief.json",
  { method: "HEAD", headers: { ...auth, "if-none-match": '"abc"' } }), env);
assert.equal(r.status, 304, "HEAD If-None-Match -> 304");

// Error shapes, no uncaught throws (Data BLOCK #3)
r = await handle(req("/v1/objects/raw%2F%E0%A4%A", { headers: auth }), env);
assert.equal(r.status, 400, "malformed %-encoding -> 400");
assert.equal((await r.json()).error.code, "bad_request");
r = await handle(req("/v1/list?prefix=manifests/&cursor=bogus", { headers: auth }), env);
assert.equal(r.status, 400, "invalid cursor -> 400");
assert.equal((await r.json()).error.code, "bad_request");

// Nits: Allow header, limit bounds, lowercase bearer, HEAD convention
r = await handle(req("/v1/objects/normalized%2Fx.json", { method: "PUT", headers: auth }), env);
assert.equal(r.headers.get("allow"), "GET, HEAD");
r = await handle(req("/v1/list?prefix=manifests/&limit=1001", { headers: auth }), env);
assert.equal(r.status, 400, "limit >1000 -> 400");
r = await handle(req("/v1/list?prefix=manifests/&limit=1e3", { headers: auth }), env);
assert.equal(r.status, 400, "limit=1e3 -> 400");
r = await handle(req("/v1/list?prefix=manifests/",
  { headers: { authorization: "bearer test-token" } }), env);
assert.equal(r.status, 200, "lowercase bearer accepted");
r = await handle(req("/v1/list?prefix=manifests/", { method: "HEAD", headers: auth }), env);
assert.equal(r.status, 405, "HEAD /v1/list -> 405");
assert.equal(r.headers.get("allow"), "GET");

// Curated write endpoint
const writeAuth = { authorization: "Bearer write-token", "content-type": "application/json" };
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/brief.txt",
  { method: "PUT", headers: writeAuth, body: '{"picks":[]}' }), env);
assert.equal(r.status, 201, "curated write happy path");
const created = await r.json();
assert.equal(created.key, "curated/2026-12-21/run-1/accepted/brief.txt");
assert.ok(created.etag, "201 carries etag");
assert.equal(created.size, 12);

// Written brief is readable via read token (curated/ allowlisted)
r = await handle(req("/v1/objects/curated%2F2026-12-21%2Frun-1%2Faccepted%2Fbrief.txt", { headers: auth }), env);
assert.equal(r.status, 200, "curated readable with READ_TOKEN");
assert.equal(await r.text(), '{"picks":[]}');
r = await handle(req("/v1/list?prefix=curated/", { headers: auth }), env);
assert.equal(r.status, 200, "curated listable");

// bodies/ is allowlisted (Dec 24, 2026 curation-canary finding):
// Data lists bodies/ to verify body deletion, which 403'd as
// prefix_denied before. Read-only like the other prefixes;
// no write route touches bodies/.
r = await handle(req("/v1/objects/bodies%2F2026-12-24%2Fabc123.txt", { headers: auth }), env);
assert.equal(r.status, 200, "bodies/ readable with READ_TOKEN");
assert.equal(await r.text(), "article_id: abc123\n---\nbody text");
r = await handle(req("/v1/list?prefix=bodies/", { headers: auth }), env);
assert.equal(r.status, 200, "bodies/ listable");
assert.equal((await r.json()).keys.length, 1);

// curated-index/ is allowlisted read-only (decision-index
// slices 2a + 4): independent read-back of persisted triage
// reports and per-date index objects. No write route is
// widened -- PUT/batch/DELETE construct curated/ keys only.
r = await handle(req("/v1/objects/curated-index%2Ftriage-reports%2F2026-12-25%2Frun-1.json", { headers: auth }), env);
assert.equal(r.status, 200, "triage report readable with READ_TOKEN");
assert.equal(await r.text(), '{"schema":"triage-report/v1"}');
r = await handle(req("/v1/list?prefix=curated-index/triage-reports/", { headers: auth }), env);
assert.equal(r.status, 200, "triage-reports/ listable");
assert.equal((await r.json()).keys.length, 1);
r = await handle(req("/v1/objects/curated-index%2F2026-12-25.json", { headers: auth }), env);
assert.equal(r.status, 200, "index object readable with READ_TOKEN (slice 4)");
assert.equal(await r.text(), '{"schema":"decision-index/v1"}');
r = await handle(req("/v1/list?prefix=curated-index/", { headers: auth }), env);
assert.equal(r.status, 200, "full curated-index/ listable (slice 4)");
assert.equal((await r.json()).keys.length, 2);
r = await handle(req("/v1/curated/../curated-index/triage-reports/2026-12-25/run-1.json",
  { method: "PUT", headers: writeAuth, body: "{}" }), env);
assert.notEqual(r.status, 201, "curated PUT cannot escape into curated-index/");
assert.equal(store.get("curated-index/triage-reports/2026-12-25/run-1.json").body,
  '{"schema":"triage-report/v1"}', "triage report unmodified by write attempt");
r = await handle(req("/v1/curated/batch",
  { method: "PUT", headers: writeAuth,
    body: JSON.stringify({ items: [{ key: "../curated-index/triage-reports/2026-12-25/run-2.json", body: "{}" }] }) }), env);
assert.ok(!store.has("curated-index/triage-reports/2026-12-25/run-2.json"),
  "batch cannot write into curated-index/");

// READ_TOKEN must not authorize writes
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/other.txt",
  { method: "PUT", headers: { ...auth, "content-type": "application/json" }, body: "{}" }), env);
assert.equal(r.status, 401, "read token rejected for write");
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/other.txt",
  { method: "PUT", headers: { "content-type": "application/json" }, body: "{}" }), env);
assert.equal(r.status, 401, "no token rejected for write");

// Create-only: overwrite -> 409
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/brief.txt",
  { method: "PUT", headers: writeAuth, body: '{"picks":[1]}' }), env);
assert.equal(r.status, 409, "overwrite -> 409");
assert.equal((await r.json()).error.code, "conflict");

// Create-only under concurrency: two simultaneous PUTs to a fresh key,
// exactly one wins (201), the loser gets 409 via conditional-put null,
// and the stored body is the winner's (Data BLOCK B1 race).
const raceKey = "/v1/curated/2026-12-21/run-1/accepted/race.txt";
const raceResults = await Promise.all([
  handle(req(raceKey, { method: "PUT", headers: writeAuth, body: '{"writer":"a"}' }), env),
  handle(req(raceKey, { method: "PUT", headers: writeAuth, body: '{"writer":"b"}' }), env),
]);
assert.deepEqual(raceResults.map((x) => x.status).sort(), [201, 409],
  "concurrent create: one 201, one 409");
const raceStored = store.get("curated/2026-12-21/run-1/accepted/race.txt").body;
assert.ok(raceStored === '{"writer":"a"}' || raceStored === '{"writer":"b"}',
  "stored body is a single writer's, not overwritten after 201");
r = await handle(req(raceKey, { method: "PUT", headers: writeAuth, body: '{"writer":"c"}' }), env);
assert.equal(r.status, 409, "post-race overwrite -> 409");
assert.equal(store.get("curated/2026-12-21/run-1/accepted/race.txt").body, raceStored,
  "losing writes never modify stored body");

// Oversize -> 413, bad content-type -> 415
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/big.txt",
  { method: "PUT", headers: writeAuth, body: "x".repeat(1024 * 1024 + 1) }), env);
assert.equal(r.status, 413, "oversize -> 413");
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/x.txt",
  { method: "PUT", headers: { authorization: "Bearer write-token", "content-type": "application/octet-stream" }, body: "zz" }), env);
assert.equal(r.status, 415, "bad content-type -> 415");

// accepted/rejects-headline.txt refused: matches the brief arm
// but enumeration rejects it, so never create that key.
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/rejects-headline.txt",
  { method: "PUT", headers: writeAuth, body: "log" }), env);
assert.equal(r.status, 400, "accepted/rejects-headline.txt -> 400");
assert.ok(!store.has("curated/2026-12-21/run-1/accepted/rejects-headline.txt"),
  "headline log not created under accepted/");

// Traversal / malformed encoding -> 400, cannot escape curated/
r = await handle(req("/v1/curated/..%2Fraw%2Fevil.json",
  { method: "PUT", headers: writeAuth, body: "{}" }), env);
assert.equal(r.status, 400, "traversal -> 400");
assert.ok(!store.has("raw/evil.json"), "no escape from curated/");
r = await handle(req("/v1/curated/%E0%A4%A",
  { method: "PUT", headers: writeAuth, body: "{}" }), env);
assert.equal(r.status, 400, "malformed encoding -> 400");

// Unset WRITE_TOKEN fails closed even with a presented token
const envNoWrite = { BUCKET, READ_TOKEN: "test-token" };
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/brief2.txt",
  { method: "PUT", headers: writeAuth, body: "{}" }), envNoWrite);
assert.equal(r.status, 503, "unset WRITE_TOKEN -> 503 fail-closed");
assert.ok(!store.has("curated/2026-12-21/run-1/accepted/brief2.txt"), "nothing written when unconfigured");

// Non-PUT/DELETE on curated route -> 405
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/brief.txt", { headers: auth }), env);
assert.equal(r.status, 405, "GET curated route -> 405");
assert.equal(r.headers.get("allow"), "PUT, DELETE");

// Curated delete endpoint: two confirmations, single exact key.
// Seed a brief to delete plus a bystander that must survive.
const delWrite = { authorization: "Bearer write-token", "content-type": "application/json" };
r = await handle(req("/v1/curated/2026-10-01/run-old/accepted/old-brief.txt",
  { method: "PUT", headers: delWrite, body: '{"picks":["old"]}' }), env);
assert.equal(r.status, 201, "seed brief to delete");
const delEtag = (await r.json()).etag;
const delPath = "/v1/curated/2026-10-01/run-old/accepted/old-brief.txt";
const delKey = "curated/2026-10-01/run-old/accepted/old-brief.txt";
const delAuth = { authorization: "Bearer write-token" };
const goodConfirm = { ...delAuth, "if-match": `"${delEtag}"`, "x-confirm-delete": delKey };

// READ_TOKEN / no token must not authorize deletes
r = await handle(req(delPath, { method: "DELETE", headers: { ...auth, "if-match": `"${delEtag}"`, "x-confirm-delete": delKey } }), env);
assert.equal(r.status, 401, "read token rejected for delete");
r = await handle(req(delPath, { method: "DELETE", headers: { "if-match": `"${delEtag}"`, "x-confirm-delete": delKey } }), env);
assert.equal(r.status, 401, "no token rejected for delete");
assert.ok(store.has(delKey), "unauthorized deletes remove nothing");

// Missing / mismatched If-Match
r = await handle(req(delPath, { method: "DELETE", headers: { ...delAuth, "x-confirm-delete": delKey } }), env);
assert.equal(r.status, 428, "missing If-Match -> 428");
assert.equal((await r.json()).error.code, "precondition_required");
r = await handle(req(delPath, { method: "DELETE", headers: { ...delAuth, "if-match": '"wrong-etag"', "x-confirm-delete": delKey } }), env);
assert.equal(r.status, 412, "mismatched If-Match -> 412");
r = await handle(req(delPath, { method: "DELETE", headers: { ...delAuth, "if-match": "*", "x-confirm-delete": delKey } }), env);
assert.equal(r.status, 412, "If-Match * is not a read proof -> 412");
assert.ok(store.has(delKey), "failed If-Match removes nothing");

// Missing / mismatched confirm header
r = await handle(req(delPath, { method: "DELETE", headers: { ...delAuth, "if-match": `"${delEtag}"` } }), env);
assert.equal(r.status, 428, "missing X-Confirm-Delete -> 428");
r = await handle(req(delPath, { method: "DELETE", headers: { ...delAuth, "if-match": `"${delEtag}"`, "x-confirm-delete": "curated/2026-10-01/other.json" } }), env);
assert.equal(r.status, 412, "mismatched X-Confirm-Delete -> 412");
assert.ok(store.has(delKey), "failed confirm removes nothing");

// Nonexistent key -> 404; traversal/glob -> 400, no escape
r = await handle(req("/v1/curated/2026-10-01/nope.json",
  { method: "DELETE", headers: { ...delAuth, "if-match": '"x"', "x-confirm-delete": "curated/2026-10-01/nope.json" } }), env);
assert.equal(r.status, 404, "nonexistent key -> 404");
r = await handle(req("/v1/curated/..%2Fraw%2Fevil.json",
  { method: "DELETE", headers: { ...delAuth, "if-match": '"x"', "x-confirm-delete": "curated/../raw/evil.json" } }), env);
assert.equal(r.status, 400, "traversal delete -> 400");
r = await handle(req("/v1/curated/2026-10-01%2F*",
  { method: "DELETE", headers: { ...delAuth, "if-match": '"x"', "x-confirm-delete": "curated/2026-10-01/*" } }), env);
assert.equal(r.status, 400, "glob delete -> 400");
r = await handle(req("/v1/curated/%E0%A4%A", { method: "DELETE", headers: delAuth }), env);
assert.equal(r.status, 400, "malformed encoding delete -> 400");

// Unset WRITE_TOKEN fails closed
r = await handle(req(delPath, { method: "DELETE", headers: goodConfirm }), envNoWrite);
assert.equal(r.status, 503, "unset WRITE_TOKEN delete -> 503 fail-closed");
assert.ok(store.has(delKey), "unconfigured delete removes nothing");

// Happy path: 200 with deleted key + etag, object gone, others untouched
const bystanderBefore = store.get("curated/2026-12-21/run-1/accepted/brief.txt");
r = await handle(req(delPath, { method: "DELETE", headers: goodConfirm }), env);
assert.equal(r.status, 200, "delete happy path");
const deleted = await r.json();
assert.equal(deleted.deleted, delKey);
assert.equal(deleted.etag, delEtag);
assert.ok(!store.has(delKey), "object actually gone after delete");
assert.equal(store.get("curated/2026-12-21/run-1/accepted/brief.txt"), bystanderBefore,
  "other keys untouched by delete");
r = await handle(req("/v1/objects/curated%2F2026-10-01%2Frun-old%2Faccepted%2Fold-brief.txt", { headers: auth }), env);
assert.equal(r.status, 404, "deleted brief no longer readable");
r = await handle(req(delPath, { method: "DELETE", headers: goodConfirm }), env);
assert.equal(r.status, 404, "second delete of same key -> 404");

// curated/latest pointer retired (Dec 25, 2026): per-article
// records under curated/<date>/<run-id>/ are read list-based;
// there is no single-brief latest route. GET falls through to
// the curated write-route method check (405), and "latest"
// stays a reserved suffix so it can never be written as a key.
r = await handle(req("/v1/curated/latest", { headers: auth }), env);
assert.equal(r.status, 405, "GET curated/latest retired -> 405");
assert.equal(r.headers.get("allow"), "PUT, DELETE");
r = await handle(req("/v1/curated/latest",
  { method: "PUT", headers: writeAuth, body: "{}" }), env);
assert.equal(r.status, 400, "PUT curated/latest reserved suffix -> 400");
r = await handle(req("/v1/curated/batch",
  { method: "DELETE", headers: delAuth }), env);
assert.equal(r.status, 405, "DELETE curated/batch is the batch route -> 405");
assert.ok(!store.has("curated/latest") && !store.has("curated/batch"),
  "reserved keys never stored");
// Batch items may not use reserved names either.
r = await handle(req("/v1/curated/batch", {
  method: "PUT",
  headers: { authorization: "Bearer write-token", "content-type": "application/json" },
  body: JSON.stringify({ items: [{ key: "latest", body: "{}" }] }),
}), env);
assert.equal(r.status, 207, "batch reserved key -> per-item error");
assert.ok(!store.has("curated/latest"), "batch latest never stored");

// Batch write
const batchAuth = { authorization: "Bearer write-token", "content-type": "application/json" };
const batch = (items, headers = batchAuth, envOverride = env) =>
  handle(req("/v1/curated/batch",
    { method: "PUT", headers, body: JSON.stringify({ items }) }), envOverride);

r = await batch([
  { key: "2026-12-21/run-1/accepted/a.txt", body: '{"a":1}' },
  { key: "2026-12-21/run-1/rejected/b.reject.txt", content_type: "text/markdown", body: "# b" },
]);
assert.equal(r.status, 200, "batch all created -> 200");
let batchBody = await r.json();
assert.deepEqual(batchBody.results.map((x) => x.status), ["created", "created"]);
assert.equal(batchBody.created, 2);
assert.ok(batchBody.results[0].etag, "batch result carries etag");
assert.equal(store.get("curated/2026-12-21/run-1/rejected/b.reject.txt").httpMetadata.contentType,
  "text/markdown");

// Mixed batch: conflict + created + bad key + bad type -> 207, non-atomic
r = await batch([
  { key: "2026-12-21/run-1/accepted/a.txt", body: '{"a":2}' },
  { key: "2026-12-21/run-1/accepted/c.txt", body: '{"c":1}' },
  { key: "../raw/evil.json", body: "{}" },
  { key: "2026-12-21/run-1/accepted/d.txt", content_type: "application/octet-stream", body: "zz" },
  { key: "2026-12-21/run-1/accepted/e.txt", body: "" },
]);
assert.equal(r.status, 207, "mixed batch -> 207");
batchBody = await r.json();
assert.deepEqual(batchBody.results.map((x) => x.status),
  ["conflict", "created", "error", "error", "error"]);
assert.deepEqual([batchBody.created, batchBody.conflicts, batchBody.errors], [1, 1, 3]);
assert.ok(store.has("curated/2026-12-21/run-1/accepted/c.txt"),
  "non-atomic: created item stays despite sibling failures");
assert.equal(store.get("curated/2026-12-21/run-1/accepted/a.txt").body, '{"a":1}',
  "conflict item not overwritten");
assert.ok(!store.has("raw/evil.json"), "batch traversal cannot escape curated/");

// Duplicate key within one batch: first wins, second conflicts
r = await batch([
  { key: "2026-12-21/run-1/accepted/dup.txt", body: '{"n":1}' },
  { key: "2026-12-21/run-1/accepted/dup.txt", body: '{"n":2}' },
]);
assert.equal(r.status, 207, "duplicate-in-batch -> 207");
assert.deepEqual((await r.json()).results.map((x) => x.status), ["created", "conflict"]);
assert.equal(store.get("curated/2026-12-21/run-1/accepted/dup.txt").body, '{"n":1}');

// Batch auth: read token / no token -> 401, unset WRITE_TOKEN -> 503
r = await batch([{ key: "x.json", body: "{}" }],
  { ...auth, "content-type": "application/json" });
assert.equal(r.status, 401, "read token rejected for batch");
r = await batch([{ key: "x.json", body: "{}" }], { "content-type": "application/json" });
assert.equal(r.status, 401, "no token rejected for batch");
r = await batch([{ key: "2026-12-21/run-1/accepted/never.txt", body: "{}" }],
  batchAuth, envNoWrite);
assert.equal(r.status, 503, "unset WRITE_TOKEN batch -> 503 fail-closed");
assert.ok(!store.has("curated/2026-12-21/run-1/accepted/never.txt"),
  "nothing written when unconfigured");
r = await handle(req("/v1/curated/batch", { headers: auth }), env);
assert.equal(r.status, 405, "GET batch -> 405");
assert.equal(r.headers.get("allow"), "PUT");

// Batch envelope validation writes nothing
r = await handle(req("/v1/curated/batch",
  { method: "PUT", headers: batchAuth, body: "not json" }), env);
assert.equal(r.status, 400, "malformed batch JSON -> 400");
r = await batch([]);
assert.equal(r.status, 400, "empty items -> 400");
r = await batch(Array.from({ length: 51 },
  (_, i) => ({ key: `2026-12-21/run-1/accepted/many${i}.txt`, body: "{}" })));
assert.equal(r.status, 400, "51 items -> 400 over item cap");
assert.ok(!store.has("curated/2026-12-21/run-1/accepted/many0.txt"),
  "over-cap batch writes nothing");
r = await batch(Array.from({ length: 5 },
  (_, i) => ({ key: `2026-12-21/run-1/accepted/heavy${i}.txt`, body: "x".repeat(900 * 1024) })));
assert.equal(r.status, 413, "item bodies over 4 MiB total -> 413");
assert.ok(!store.has("curated/2026-12-21/run-1/accepted/heavy0.txt"),
  "over-size batch writes nothing");
r = await batch([{ key: "2026-12-21/run-1/accepted/big.txt", body: "x".repeat(1024 * 1024 + 1) }]);
assert.equal(r.status, 207, "single oversize item -> per-item error");
batchBody = await r.json();
assert.equal(batchBody.results[0].status, "error");
assert.equal(batchBody.results[0].error.code, "payload_too_large");

// Layout ruling Dec 25, 2026: flat curated writes refused,
// split-layout reject record writable, bodies-rejected/ read-only.
r = await handle(req("/v1/curated/2026-12-21/run-1/flat.txt",
  { method: "PUT", headers: writeAuth, body: "{}" }), env);
assert.equal(r.status, 400, "flat curated write -> 400");
assert.ok(!store.has("curated/2026-12-21/run-1/flat.txt"),
  "flat write stores nothing");
r = await handle(req("/v1/curated/2026-12-21/run-1/accepted/nope.reject.txt",
  { method: "PUT", headers: writeAuth, body: "{}" }), env);
assert.equal(r.status, 400, "reject record under accepted/ -> 400");
store.set("bodies-rejected/2026-12-24/def456.txt",
  { body: "rejected body", etag: "b2", size: 13, httpMetadata: {} });
r = await handle(req("/v1/objects/bodies-rejected%2F2026-12-24%2Fdef456.txt",
  { headers: auth }), env);
assert.equal(r.status, 200, "bodies-rejected/ readable with READ_TOKEN");
r = await handle(req("/v1/list?prefix=bodies-rejected/", { headers: auth }), env);
assert.equal(r.status, 200, "bodies-rejected/ listable");
assert.equal((await r.json()).keys.length, 1);

// Deletion-correction records: superseding reject record is
// writable single + batch; malformed versions and an
// accepted/-folder correction are refused and store nothing.
r = await handle(req(
  "/v1/curated/2026-12-21/run-1/rejected/b.reject.superseding-1.txt",
  { method: "PUT", headers: writeAuth, body: "correction" }), env);
assert.equal(r.status, 201, "superseding correction PUT -> 201");
assert.ok(store.has(
  "curated/2026-12-21/run-1/rejected/b.reject.superseding-1.txt"),
  "correction stored beside original");
r = await batch([
  { key: "2026-12-21/run-1/rejected/c.reject.superseding-2.txt",
    content_type: "text/plain", body: "correction 2" },
]);
assert.equal(r.status, 200, "batch superseding correction -> 200");
batchBody = await r.json();
assert.deepEqual(batchBody.results.map((x) => x.status), ["created"]);
for (const bad of ["b.reject.superseding-0.txt",
                   "b.reject.superseding-x.txt"]) {
  r = await handle(req(`/v1/curated/2026-12-21/run-1/rejected/${bad}`,
    { method: "PUT", headers: writeAuth, body: "nope" }), env);
  assert.equal(r.status, 400, `rejected/${bad} -> 400`);
  assert.ok(!store.has(`curated/2026-12-21/run-1/rejected/${bad}`),
    `rejected/${bad} stores nothing`);
}
r = await handle(req(
  "/v1/curated/2026-12-21/run-1/accepted/b.reject.superseding-1.txt",
  { method: "PUT", headers: writeAuth, body: "nope" }), env);
assert.equal(r.status, 400, "correction under accepted/ -> 400");
assert.ok(!store.has(
  "curated/2026-12-21/run-1/accepted/b.reject.superseding-1.txt"),
  "accepted/ correction stores nothing");

console.log("test_worker.mjs: all assertions passed");
