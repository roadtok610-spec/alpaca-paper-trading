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

const env = { BUCKET, READ_TOKEN: "test-token" };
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

console.log("test_worker.mjs: all assertions passed");
