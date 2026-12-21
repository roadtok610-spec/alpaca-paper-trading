// Offline tests for worker.js against a mock R2 bucket.
// Run: node pipeline/read-api/tests/test_worker.mjs
import assert from "node:assert";
import { handle } from "../worker.js";

const store = new Map([
  ["normalized/2026-12-21/brief.json", { body: '{"ok":true}', etag: "abc", size: 11, httpMetadata: { contentType: "application/json" } }],
  ["manifests/2026-12-21T1400.json", { body: '{"run":1}', etag: "m1", size: 9, httpMetadata: {} }],
  ["manifests/2026-12-21T1500.json", { body: '{"run":2}', etag: "m2", size: 9, httpMetadata: {} }],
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
  async list({ prefix, limit, cursor }) {
    if (cursor === "bogus") throw new Error("invalid cursor");
    const objects = [...store.entries()]
      .filter(([k]) => k.startsWith(prefix))
      .sort(([a], [b]) => (a < b ? -1 : 1))
      .slice(0, limit)
      .map(([key, o]) => ({ key, size: o.size, etag: o.etag, uploaded: new Date(0) }));
    return { objects, truncated: false, cursor: undefined };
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
r = await handle(req("/v1/curated/2026-12-21/brief.json",
  { method: "PUT", headers: writeAuth, body: '{"picks":[]}' }), env);
assert.equal(r.status, 201, "curated write happy path");
const created = await r.json();
assert.equal(created.key, "curated/2026-12-21/brief.json");
assert.ok(created.etag, "201 carries etag");
assert.equal(created.size, 12);

// Written brief is readable via read token (curated/ allowlisted)
r = await handle(req("/v1/objects/curated%2F2026-12-21%2Fbrief.json", { headers: auth }), env);
assert.equal(r.status, 200, "curated readable with READ_TOKEN");
assert.equal(await r.text(), '{"picks":[]}');
r = await handle(req("/v1/list?prefix=curated/", { headers: auth }), env);
assert.equal(r.status, 200, "curated listable");

// READ_TOKEN must not authorize writes
r = await handle(req("/v1/curated/2026-12-21/other.json",
  { method: "PUT", headers: { ...auth, "content-type": "application/json" }, body: "{}" }), env);
assert.equal(r.status, 401, "read token rejected for write");
r = await handle(req("/v1/curated/2026-12-21/other.json",
  { method: "PUT", headers: { "content-type": "application/json" }, body: "{}" }), env);
assert.equal(r.status, 401, "no token rejected for write");

// Create-only: overwrite -> 409
r = await handle(req("/v1/curated/2026-12-21/brief.json",
  { method: "PUT", headers: writeAuth, body: '{"picks":[1]}' }), env);
assert.equal(r.status, 409, "overwrite -> 409");
assert.equal((await r.json()).error.code, "conflict");

// Create-only under concurrency: two simultaneous PUTs to a fresh key,
// exactly one wins (201), the loser gets 409 via conditional-put null,
// and the stored body is the winner's (Data BLOCK B1 race).
const raceKey = "/v1/curated/2026-12-21/race.json";
const raceResults = await Promise.all([
  handle(req(raceKey, { method: "PUT", headers: writeAuth, body: '{"writer":"a"}' }), env),
  handle(req(raceKey, { method: "PUT", headers: writeAuth, body: '{"writer":"b"}' }), env),
]);
assert.deepEqual(raceResults.map((x) => x.status).sort(), [201, 409],
  "concurrent create: one 201, one 409");
const raceStored = store.get("curated/2026-12-21/race.json").body;
assert.ok(raceStored === '{"writer":"a"}' || raceStored === '{"writer":"b"}',
  "stored body is a single writer's, not overwritten after 201");
r = await handle(req(raceKey, { method: "PUT", headers: writeAuth, body: '{"writer":"c"}' }), env);
assert.equal(r.status, 409, "post-race overwrite -> 409");
assert.equal(store.get("curated/2026-12-21/race.json").body, raceStored,
  "losing writes never modify stored body");

// Oversize -> 413, bad content-type -> 415
r = await handle(req("/v1/curated/big.json",
  { method: "PUT", headers: writeAuth, body: "x".repeat(1024 * 1024 + 1) }), env);
assert.equal(r.status, 413, "oversize -> 413");
r = await handle(req("/v1/curated/x.bin",
  { method: "PUT", headers: { authorization: "Bearer write-token", "content-type": "application/octet-stream" }, body: "zz" }), env);
assert.equal(r.status, 415, "bad content-type -> 415");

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
r = await handle(req("/v1/curated/2026-12-21/brief2.json",
  { method: "PUT", headers: writeAuth, body: "{}" }), envNoWrite);
assert.equal(r.status, 503, "unset WRITE_TOKEN -> 503 fail-closed");
assert.ok(!store.has("curated/2026-12-21/brief2.json"), "nothing written when unconfigured");

// Non-PUT on curated route -> 405
r = await handle(req("/v1/curated/2026-12-21/brief.json", { headers: auth }), env);
assert.equal(r.status, 405, "GET curated route -> 405");
assert.equal(r.headers.get("allow"), "PUT");

console.log("test_worker.mjs: all assertions passed");
