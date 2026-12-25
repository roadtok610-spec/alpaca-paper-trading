// Worker in front of R2 bucket `paper-alpaca-data`: read API plus a
// narrow curated-write endpoint for Data's editorial briefs.
// Bindings: env.BUCKET (R2), env.READ_TOKEN + env.WRITE_TOKEN (secrets).

const ALLOWED_PREFIXES = ["raw/", "normalized/", "manifests/", "curated/", "bodies/"];
// bodies/ holds scraped article bodies (bodies/<date>/<id>.txt).
// Read-only, same token model as the other prefixes: Data needs
// to list bodies/ to verify body deletion by the deletion
// lifecycle (Dec 24, 2026 curation canary finding -- the
// process doc requires list-verification, which 403'd as
// prefix_denied before this). No write route touches bodies/.
const MAX_CURATED_BYTES = 1024 * 1024; // 1 MiB
const CURATED_CONTENT_TYPES = new Set([
  "application/json",
  "application/x-ndjson",
  "text/markdown",
  "text/plain",
]);
const MAX_LIST_LIMIT = 1000;
const MAX_BATCH_ITEMS = 50;
const MAX_BATCH_BYTES = 4 * 1024 * 1024; // sum of item bodies
const MAX_LATEST_SCAN_KEYS = 10000; // list pages of 1000; retention keeps us far below
// Brief versioning convention: curated/YYYY-MM-DD/brief.v<N>.json,
// corrections increment N (create-only; no conditional overwrite).
const BRIEF_KEY_RE = /^curated\/(\d{4}-\d{2}-\d{2})\/brief\.v(\d+)\.json$/;
// Route names under curated/ that are not object keys.
const RESERVED_CURATED_SUFFIXES = new Set(["latest", "batch"]);

function jsonError(status, code, message, extraHeaders) {
  return new Response(JSON.stringify({ error: { code, message } }), {
    status,
    headers: { "content-type": "application/json", ...(extraHeaders || {}) },
  });
}

// Parse If-None-Match: returns "*" or a list of bare etags (weak
// prefix and quotes stripped), or null when absent.
function parseIfNoneMatch(header) {
  if (!header) return null;
  const trimmed = header.trim();
  if (trimmed === "*") return "*";
  return trimmed.split(",").map((t) => t.trim().replace(/^W\//, "").replace(/^"|"$/g, ""));
}

// Constant-time comparison; length leak is accepted (token length
// is not the secret), content timing is not.
function tokenMatches(provided, expected) {
  if (typeof provided !== "string" || typeof expected !== "string") return false;
  if (provided.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < provided.length; i++) {
    diff |= provided.charCodeAt(i) ^ expected.charCodeAt(i);
  }
  return diff === 0;
}

function authorized(request, env, secretName = "READ_TOKEN") {
  const header = request.headers.get("authorization") || "";
  const match = header.match(/^Bearer (.+)$/i);
  return match !== null && tokenMatches(match[1], env[secretName]);
}

function prefixAllowed(key) {
  // Reject traversal and absolute-ish keys before the allowlist check.
  if (key.includes("..") || key.startsWith("/")) return false;
  return ALLOWED_PREFIXES.some((p) => key.startsWith(p));
}

function objectHeaders(obj) {
  const headers = new Headers();
  headers.set("etag", `"${obj.etag}"`);
  headers.set("cache-control", "private, max-age=300");
  if (obj.httpMetadata && obj.httpMetadata.contentType) {
    headers.set("content-type", obj.httpMetadata.contentType);
  }
  return headers;
}

async function handleGetObject(request, env, key) {
  if (!prefixAllowed(key)) {
    return jsonError(403, "prefix_denied", "key outside allowlisted prefixes");
  }
  const inm = parseIfNoneMatch(request.headers.get("if-none-match"));
  const rangeHeader = request.headers.get("range");

  let range;
  if (rangeHeader && request.method === "GET") {
    const m = rangeHeader.match(/^bytes=(\d+)-(\d*)$/);
    if (!m) return jsonError(416, "range_not_satisfiable", "unsupported range (single bytes=start-end only; suffix/multi unsupported)");
    const offset = Number(m[1]);
    range = m[2] === "" ? { offset } : { offset, length: Number(m[2]) - offset + 1 };
    if (range.length !== undefined && range.length <= 0) {
      return jsonError(416, "range_not_satisfiable", "empty range");
    }
  }

  try {
    if (request.method === "HEAD" || range) {
      // Head first: size is needed to clamp/reject ranges, and HEAD
      // never reads a body. (HeadObject is Class B, same as Get.)
      const head = await env.BUCKET.head(key);
      if (!head) return jsonError(404, "not_found", "no such object");
      if (inm === "*" || (Array.isArray(inm) && inm.includes(head.etag))) {
        return new Response(null, { status: 304, headers: objectHeaders(head) });
      }
      if (request.method === "HEAD") {
        const headers = objectHeaders(head);
        headers.set("content-length", String(head.size));
        return new Response(null, { status: 200, headers });
      }
      if (range.offset >= head.size) {
        return jsonError(416, "range_not_satisfiable", "range beyond end of object",
          { "content-range": `bytes */${head.size}` });
      }
      const end = Math.min(
        range.offset + (range.length === undefined ? head.size - range.offset : range.length) - 1,
        head.size - 1);
      const obj = await env.BUCKET.get(key, { range: { offset: range.offset, length: end - range.offset + 1 } });
      if (!obj) return jsonError(404, "not_found", "no such object");
      const headers = objectHeaders(obj);
      headers.set("content-range", `bytes ${range.offset}-${end}/${head.size}`);
      headers.set("content-length", String(end - range.offset + 1));
      return new Response(obj.body, { status: 206, headers });
    }

    // Conditional GET via R2 onlyIf: on etag match R2 returns the
    // object metadata without a body, so no body is read/transferred.
    if (Array.isArray(inm) && inm.length === 1) {
      const obj = await env.BUCKET.get(key, { onlyIf: { etagDoesNotMatch: inm[0] } });
      if (!obj) return jsonError(404, "not_found", "no such object");
      if (obj.body === undefined || obj.body === null) {
        return new Response(null, { status: 304, headers: objectHeaders(obj) });
      }
      return new Response(obj.body, { status: 200, headers: objectHeaders(obj) });
    }
    if (inm) {
      const head = await env.BUCKET.head(key);
      if (!head) return jsonError(404, "not_found", "no such object");
      if (inm === "*" || inm.includes(head.etag)) {
        return new Response(null, { status: 304, headers: objectHeaders(head) });
      }
    }
    const obj = await env.BUCKET.get(key);
    if (!obj) return jsonError(404, "not_found", "no such object");
    return new Response(obj.body, { status: 200, headers: objectHeaders(obj) });
  } catch (e) {
    return jsonError(500, "internal", "storage read failed");
  }
}

async function handleList(request, env, url) {
  const prefix = url.searchParams.get("prefix");
  if (!prefix) return jsonError(400, "bad_request", "prefix is required");
  if (!prefixAllowed(prefix)) {
    return jsonError(403, "prefix_denied", "prefix outside allowlisted prefixes");
  }
  const limitRaw = url.searchParams.get("limit") || "100";
  if (!/^\d+$/.test(limitRaw)) {
    return jsonError(400, "bad_request", "limit must be a positive integer");
  }
  const limit = Number(limitRaw);
  if (limit < 1 || limit > MAX_LIST_LIMIT) {
    return jsonError(400, "bad_request", `limit must be between 1 and ${MAX_LIST_LIMIT}`);
  }
  const cursor = url.searchParams.get("cursor") || undefined;

  let page;
  try {
    page = await env.BUCKET.list({ prefix, limit, cursor });
  } catch (e) {
    return jsonError(400, "bad_request", "invalid cursor");
  }
  const body = {
    keys: page.objects.map((o) => ({
      key: o.key,
      size: o.size,
      etag: o.etag,
      uploaded: o.uploaded ? new Date(o.uploaded).toISOString() : undefined,
    })),
    truncated: page.truncated,
    next_cursor: page.truncated ? page.cursor : null,
  };
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

async function handleLatestManifest(request, env) {
  // Manifest keys are timestamp-prefixed, so the greatest key is newest.
  let cursor;
  let latest = null;
  let obj;
  try {
  do {
    const page = await env.BUCKET.list({ prefix: "manifests/", limit: 1000, cursor });
    for (const o of page.objects) {
      if (!latest || o.key > latest) latest = o.key;
    }
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
  if (!latest) return jsonError(404, "not_found", "no manifest yet");
  obj = await env.BUCKET.get(latest);
  if (!obj) return jsonError(404, "not_found", "manifest vanished");
  } catch (e) {
    return jsonError(500, "internal", "storage read failed");
  }
  const headers = objectHeaders(obj);
  headers.set("x-manifest-key", latest);
  if (!headers.has("content-type")) headers.set("content-type", "application/json");
  return new Response(obj.body, { status: 200, headers });
}

// Shared curated-suffix validation. strict (DELETE) also rejects
// glob characters; PUT/batch allow them as ordinary key characters.
function curatedSuffixInvalid(suffix, strict = false) {
  if (typeof suffix !== "string" || !suffix || suffix.includes("..") ||
      suffix.startsWith("/") || suffix.includes("\\") ||
      /[\u0000-\u001f\u007f]/.test(suffix) ||
      RESERVED_CURATED_SUFFIXES.has(suffix)) {
    return true;
  }
  return strict && (suffix.includes("*") || suffix.includes("?"));
}

async function handleLatestCurated(request, env) {
  // Latest = highest brief version of the newest date, by the
  // versioning convention (numeric version compare: v10 > v2).
  // Non-convention keys under curated/ are ignored, so a stray
  // object can never shadow the current brief. Scan cost: listing
  // is Class A, one op per 1000 keys, capped at
  // MAX_LATEST_SCAN_KEYS; ~2-month retention keeps real scans to
  // a single page. R2 list order is not relied on.
  let cursor;
  let scanned = 0;
  let best = null;
  try {
    do {
      const page = await env.BUCKET.list({ prefix: "curated/", limit: 1000, cursor });
      scanned += page.objects.length;
      for (const o of page.objects) {
        const m = o.key.match(BRIEF_KEY_RE);
        if (!m) continue;
        const candidate = { key: o.key, date: m[1], version: Number(m[2]) };
        if (!best || candidate.date > best.date ||
            (candidate.date === best.date && candidate.version > best.version)) {
          best = candidate;
        }
      }
      cursor = page.truncated ? page.cursor : undefined;
      if (cursor && scanned >= MAX_LATEST_SCAN_KEYS) {
        return jsonError(500, "scan_limit_exceeded",
          "curated/ scan cap exceeded; prune old briefs");
      }
    } while (cursor);
    if (!best) return jsonError(404, "not_found", "no curated brief yet");
    const obj = await env.BUCKET.get(best.key);
    if (!obj) return jsonError(404, "not_found", "latest brief vanished");
    const headers = objectHeaders(obj);
    headers.set("x-curated-key", best.key);
    if (!headers.has("content-type")) headers.set("content-type", "application/json");
    const inm = parseIfNoneMatch(request.headers.get("if-none-match"));
    if (inm === "*" || (Array.isArray(inm) && inm.includes(obj.etag))) {
      return new Response(null, { status: 304, headers });
    }
    return new Response(obj.body, { status: 200, headers });
  } catch (e) {
    return jsonError(500, "internal", "storage read failed");
  }
}

async function handlePutCurated(request, env, suffix) {
  // Fail closed: no WRITE_TOKEN secret configured -> writes disabled.
  if (typeof env.WRITE_TOKEN !== "string" || env.WRITE_TOKEN.length === 0) {
    return jsonError(503, "write_unavailable", "curated writes are not configured");
  }
  // WRITE_TOKEN only; READ_TOKEN deliberately does not authorize writes.
  if (!authorized(request, env, "WRITE_TOKEN")) {
    return jsonError(401, "unauthorized", "missing or incorrect write bearer token");
  }
  if (curatedSuffixInvalid(suffix)) {
    return jsonError(400, "bad_request", "invalid curated key");
  }
  const key = `curated/${suffix}`;
  const contentType = (request.headers.get("content-type") || "")
    .split(";")[0].trim().toLowerCase();
  if (!CURATED_CONTENT_TYPES.has(contentType)) {
    return jsonError(415, "unsupported_media_type",
      "content-type must be application/json, application/x-ndjson, text/markdown, or text/plain");
  }
  const declared = request.headers.get("content-length");
  if (declared !== null && /^\d+$/.test(declared) && Number(declared) > MAX_CURATED_BYTES) {
    return jsonError(413, "payload_too_large", "curated object exceeds 1 MiB cap");
  }
  let body;
  try {
    body = await request.arrayBuffer();
  } catch (e) {
    return jsonError(400, "bad_request", "could not read request body");
  }
  if (body.byteLength === 0) {
    return jsonError(400, "bad_request", "empty body");
  }
  if (body.byteLength > MAX_CURATED_BYTES) {
    return jsonError(413, "payload_too_large", "curated object exceeds 1 MiB cap");
  }
  try {
    // Create-only, atomically: conditional put with etagDoesNotMatch "*"
    // stores only if the key is absent; R2 returns null (and stores
    // nothing) when the precondition fails, including a concurrent
    // writer winning the race. Corrections are new versioned keys.
    const obj = await env.BUCKET.put(key, body, {
      onlyIf: { etagDoesNotMatch: "*" },
      httpMetadata: { contentType },
    });
    if (!obj) {
      return jsonError(409, "conflict", "object already exists; write a new versioned key");
    }
    return new Response(JSON.stringify({
      key,
      etag: obj && obj.etag ? obj.etag : undefined,
      size: body.byteLength,
    }), { status: 201, headers: { "content-type": "application/json" } });
  } catch (e) {
    return jsonError(500, "internal", "storage write failed");
  }
}

async function handleBatchCurated(request, env) {
  // Fail closed + WRITE_TOKEN only, same as single PUT.
  if (typeof env.WRITE_TOKEN !== "string" || env.WRITE_TOKEN.length === 0) {
    return jsonError(503, "write_unavailable", "curated writes are not configured");
  }
  if (!authorized(request, env, "WRITE_TOKEN")) {
    return jsonError(401, "unauthorized", "missing or incorrect write bearer token");
  }
  const contentType = (request.headers.get("content-type") || "")
    .split(";")[0].trim().toLowerCase();
  if (contentType !== "application/json") {
    return jsonError(415, "unsupported_media_type", "batch body must be application/json");
  }
  let raw;
  try {
    raw = await request.arrayBuffer();
  } catch (e) {
    return jsonError(400, "bad_request", "could not read request body");
  }
  // Bound memory before parsing: item bodies cap at MAX_BATCH_BYTES,
  // envelope overhead gets 1 MiB of slack.
  if (raw.byteLength > MAX_BATCH_BYTES + MAX_CURATED_BYTES) {
    return jsonError(413, "payload_too_large", "batch exceeds size cap");
  }
  let payload;
  try {
    payload = JSON.parse(new TextDecoder().decode(raw));
  } catch (e) {
    return jsonError(400, "bad_request", "batch body is not valid JSON");
  }
  const items = payload && payload.items;
  if (!Array.isArray(items) || items.length === 0) {
    return jsonError(400, "bad_request", "items must be a non-empty array");
  }
  if (items.length > MAX_BATCH_ITEMS) {
    return jsonError(400, "bad_request", `batch exceeds ${MAX_BATCH_ITEMS} items`);
  }
  // Structural validation + total-size cap happen before any write,
  // so a malformed envelope writes nothing. Per-item key/type/size
  // problems are reported per item below instead.
  const encoder = new TextEncoder();
  let totalBytes = 0;
  for (const item of items) {
    if (!item || typeof item.key !== "string" || typeof item.body !== "string" ||
        (item.content_type !== undefined && typeof item.content_type !== "string")) {
      return jsonError(400, "bad_request",
        "each item needs string key and body, optional string content_type");
    }
    totalBytes += encoder.encode(item.body).byteLength;
  }
  if (totalBytes > MAX_BATCH_BYTES) {
    return jsonError(413, "payload_too_large", "batch item bodies exceed 4 MiB cap");
  }

  // Non-atomic by design: items are put sequentially, each
  // create-only via conditional put; earlier successes stay even
  // if later items conflict or error. Note this saves HTTP round
  // trips only — R2 still bills one Class A put per item, so the
  // <=80 puts/run guardrail counts batch items individually.
  const results = [];
  for (const item of items) {
    const key = `curated/${item.key}`;
    const itemType = (item.content_type || "application/json")
      .split(";")[0].trim().toLowerCase();
    const body = encoder.encode(item.body);
    let error = null;
    if (curatedSuffixInvalid(item.key)) {
      error = { code: "bad_request", message: "invalid curated key" };
    } else if (!CURATED_CONTENT_TYPES.has(itemType)) {
      error = { code: "unsupported_media_type", message: "unsupported content_type" };
    } else if (body.byteLength === 0) {
      error = { code: "bad_request", message: "empty body" };
    } else if (body.byteLength > MAX_CURATED_BYTES) {
      error = { code: "payload_too_large", message: "curated object exceeds 1 MiB cap" };
    }
    if (error) {
      results.push({ key, status: "error", error });
      continue;
    }
    try {
      const obj = await env.BUCKET.put(key, body, {
        onlyIf: { etagDoesNotMatch: "*" },
        httpMetadata: { contentType: itemType },
      });
      if (!obj) {
        results.push({ key, status: "conflict",
          error: { code: "conflict", message: "object already exists; write a new versioned key" } });
      } else {
        results.push({ key, status: "created",
          etag: obj.etag ? obj.etag : undefined, size: body.byteLength });
      }
    } catch (e) {
      results.push({ key, status: "error",
        error: { code: "internal", message: "storage write failed" } });
    }
  }
  const created = results.filter((r) => r.status === "created").length;
  const conflicts = results.filter((r) => r.status === "conflict").length;
  const errors = results.length - created - conflicts;
  return new Response(JSON.stringify({ results, created, conflicts, errors }), {
    status: created === results.length ? 200 : 207,
    headers: { "content-type": "application/json" },
  });
}

async function handleDeleteCurated(request, env, suffix) {
  // Fail closed: no WRITE_TOKEN secret configured -> deletes disabled.
  if (typeof env.WRITE_TOKEN !== "string" || env.WRITE_TOKEN.length === 0) {
    return jsonError(503, "write_unavailable", "curated writes are not configured");
  }
  // WRITE_TOKEN only; READ_TOKEN deliberately does not authorize deletes.
  if (!authorized(request, env, "WRITE_TOKEN")) {
    return jsonError(401, "unauthorized", "missing or incorrect write bearer token");
  }
  // Single exact key only: no prefix/glob/bulk delete.
  if (curatedSuffixInvalid(suffix, true)) {
    return jsonError(400, "bad_request", "invalid curated key");
  }
  const key = `curated/${suffix}`;
  let head;
  try {
    head = await env.BUCKET.head(key);
  } catch (e) {
    return jsonError(500, "internal", "storage read failed");
  }
  if (!head) return jsonError(404, "not_found", "no such object");

  // Two independent confirmations, both required:
  // 1. If-Match must carry the object's current etag, proving the
  //    caller read this exact object (not just guessed a key).
  const ifMatch = request.headers.get("if-match");
  if (!ifMatch) {
    return jsonError(428, "precondition_required",
      "If-Match header with the object's current etag is required");
  }
  const presentedEtag = ifMatch.trim().replace(/^W\//, "").replace(/^"|"$/g, "");
  if (presentedEtag !== head.etag) {
    return jsonError(412, "precondition_failed", "If-Match etag does not match current object");
  }
  // 2. X-Confirm-Delete must echo the full key exactly.
  const confirm = request.headers.get("x-confirm-delete");
  if (!confirm) {
    return jsonError(428, "precondition_required",
      "X-Confirm-Delete header echoing the full key is required");
  }
  if (confirm !== key) {
    return jsonError(412, "precondition_failed", "X-Confirm-Delete does not match the key");
  }

  try {
    await env.BUCKET.delete(key);
  } catch (e) {
    return jsonError(500, "internal", "storage delete failed");
  }
  return new Response(JSON.stringify({ deleted: key, etag: head.etag }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

export async function handle(request, env) {
  const url = new URL(request.url);
  const path = url.pathname;

  if (path === "/v1/health") {
    if (request.method !== "GET") {
      return jsonError(405, "method_not_allowed", "GET only", { allow: "GET" });
    }
    return new Response(JSON.stringify({ status: "ok" }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }

  if (!path.startsWith("/v1/")) {
    return jsonError(404, "not_found", "unknown route");
  }
  if (path === "/v1/curated/latest") {
    if (request.method !== "GET") {
      return jsonError(405, "method_not_allowed", "GET only", { allow: "GET" });
    }
    if (!authorized(request, env)) {
      return jsonError(401, "unauthorized", "missing or incorrect bearer token");
    }
    return handleLatestCurated(request, env);
  }
  if (path === "/v1/curated/batch") {
    if (request.method !== "PUT") {
      return jsonError(405, "method_not_allowed", "PUT only", { allow: "PUT" });
    }
    return handleBatchCurated(request, env);
  }
  if (path.startsWith("/v1/curated/")) {
    if (request.method !== "PUT" && request.method !== "DELETE") {
      return jsonError(405, "method_not_allowed", "PUT or DELETE only", { allow: "PUT, DELETE" });
    }
    let suffix;
    try {
      suffix = decodeURIComponent(path.slice("/v1/curated/".length));
    } catch (e) {
      return jsonError(400, "bad_request", "malformed percent-encoding in key");
    }
    return request.method === "PUT"
      ? handlePutCurated(request, env, suffix)
      : handleDeleteCurated(request, env, suffix);
  }
  if (request.method !== "GET" && request.method !== "HEAD") {
    return jsonError(405, "method_not_allowed", "method not allowed on read routes", { allow: "GET, HEAD" });
  }
  if (!authorized(request, env)) {
    return jsonError(401, "unauthorized", "missing or incorrect bearer token");
  }

  if (path === "/v1/list" || path === "/v1/manifests/latest") {
    if (request.method !== "GET") {
      return jsonError(405, "method_not_allowed", "GET only", { allow: "GET" });
    }
    return path === "/v1/list" ? handleList(request, env, url) : handleLatestManifest(request, env);
  }
  if (path.startsWith("/v1/objects/")) {
    let key;
    try {
      key = decodeURIComponent(path.slice("/v1/objects/".length));
    } catch (e) {
      return jsonError(400, "bad_request", "malformed percent-encoding in key");
    }
    return handleGetObject(request, env, key);
  }
  return jsonError(404, "not_found", "unknown route");
}

export default {
  fetch(request, env) {
    return handle(request, env);
  },
};
