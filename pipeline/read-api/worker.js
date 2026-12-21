// Worker in front of R2 bucket `paper-alpaca-data`: read API plus a
// narrow curated-write endpoint for Data's editorial briefs.
// Bindings: env.BUCKET (R2), env.READ_TOKEN + env.WRITE_TOKEN (secrets).

const ALLOWED_PREFIXES = ["raw/", "normalized/", "manifests/", "curated/"];
const MAX_CURATED_BYTES = 1024 * 1024; // 1 MiB
const CURATED_CONTENT_TYPES = new Set([
  "application/json",
  "application/x-ndjson",
  "text/markdown",
  "text/plain",
]);
const MAX_LIST_LIMIT = 1000;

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

async function handlePutCurated(request, env, suffix) {
  // Fail closed: no WRITE_TOKEN secret configured -> writes disabled.
  if (typeof env.WRITE_TOKEN !== "string" || env.WRITE_TOKEN.length === 0) {
    return jsonError(503, "write_unavailable", "curated writes are not configured");
  }
  // WRITE_TOKEN only; READ_TOKEN deliberately does not authorize writes.
  if (!authorized(request, env, "WRITE_TOKEN")) {
    return jsonError(401, "unauthorized", "missing or incorrect write bearer token");
  }
  if (!suffix || suffix.includes("..") || suffix.startsWith("/") ||
      suffix.includes("\\") || /[\u0000-\u001f\u007f]/.test(suffix)) {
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
  if (path.startsWith("/v1/curated/")) {
    if (request.method !== "PUT") {
      return jsonError(405, "method_not_allowed", "PUT only", { allow: "PUT" });
    }
    let suffix;
    try {
      suffix = decodeURIComponent(path.slice("/v1/curated/".length));
    } catch (e) {
      return jsonError(400, "bad_request", "malformed percent-encoding in key");
    }
    return handlePutCurated(request, env, suffix);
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
