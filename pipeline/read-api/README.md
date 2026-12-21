# pipeline/read-api — read-only Worker in front of R2

Status: **schema + reference implementation only. NOT deployed.**
Ben approved the design Dec 21, 2026; deployment is a later,
explicit step.

## Why this exists

Agents (Primary, Data) need to read normalized data and manifests
from the R2 bucket `paper-alpaca-data` to audit the pipeline.
They cannot hold S3 key pairs: the secure-entry card supports
bearer tokens only, and S3 auth is signed-request with a
key/secret pair. Raw secrets in agent memory/files are exactly
what the guardrails forbid.

A Cloudflare Worker bound directly to the bucket solves this:
the Worker reads R2 natively (no S3 keys), and exposes a small
HTTPS read API guarded by a bearer token. The token is
card-provisioned to each agent; agents never see its value.

## Auth model

- One secret on the Worker: `READ_TOKEN` (set via
  `wrangler secret put READ_TOKEN`, never in `wrangler.toml`,
  never in this repo).
- Every `/v1/*` request except `GET /v1/health` requires
  `Authorization: Bearer <token>`. Comparison is constant-time.
- **Rotation = revocation.** Rotating `READ_TOKEN` and
  re-provisioning cards cuts off every holder of the old token.
  Per-agent tokens are a possible v2 refinement; v1 keeps one
  token because the holder set is two known agents and rotation
  is cheap.
- The ingest S3 token (GitHub secrets, bucket-scoped
  read/write) is a separate credential for Actions jobs. This
  Worker never sees it.

## Threat notes

- **Read-only by construction:** the Worker implements GET/HEAD
  only. There is no code path that writes, deletes, or lists
  outside the allowlist, so a leaked read token cannot destroy
  or alter the lake. Worst case is disclosure of news articles
  and manifests.
- **Prefix allowlist:** only keys under `raw/`, `normalized/`,
  and `manifests/` are served. All three are included because
  agent audits need raw-vs-normalized comparison (that is the
  point of the 14-day raw retention window) and manifests are
  the recall-gap record. Anything else in the bucket — present
  or future — is denied by default (403), including `..`
  traversal attempts after URL decoding.
- **No list-everything abuse:** `/v1/list` requires an
  allowlisted prefix, requires `limit` 1-1000 (400 otherwise), and paginates by
  cursor. Listing is a Class A operation in R2; the cap keeps
  a buggy or hostile client from burning the monthly Class A
  allowance with list calls. Object GETs are Class B (10M/month
  free) and conditional GETs (ETag, via R2 `onlyIf`) avoid reading or
  transferring the body on a match; the conditional operation
  itself is still Class B. Note `/v1/manifests/latest`
  full-scans `manifests/` (1000 keys/page, O(pages) Class A
  ops per call) — fine at current manifest counts, revisit if
  manifests grow past a few thousand.
- **Rate expectations:** Workers free tier is 100k requests/day.
  Agent audit traffic is orders of magnitude below that. If
  usage ever approached the cap, that itself is an anomaly to
  investigate, and the kill switch / token rotation are the
  levers.
- **No usage endpoint:** account usage comes from Cloudflare's
  GraphQL Analytics API via the analytics token (usage monitor),
  not through this Worker. Duplicating it here would widen the
  token's power for no benefit.

## API summary

Full schema: `openapi.yaml` (OpenAPI 3.1). All routes versioned
under `/v1`.

| Route | Purpose |
|---|---|
| `GET /v1/health` | Liveness, unauthenticated, reveals nothing |
| `GET /v1/objects/{key}` | Fetch one allowlisted object (Range + ETag supported) |
| `HEAD /v1/objects/{key}` | Metadata only |
| `GET /v1/list?prefix=&cursor=&limit=` | Paginated key listing under an allowlisted prefix |
| `GET /v1/manifests/latest` | Newest per-run manifest (convenience over list+get) |

Errors are JSON: `{"error": {"code": "...", "message": "..."}}`
with 401 (missing/bad token), 403 (prefix denied), 404 (no such
key), 416 (range not satisfiable), 405 (non-GET/HEAD).

## Deployment outline (future step, not done)

1. `wrangler.toml` in this folder is the template: Worker name,
   R2 binding `BUCKET` → `paper-alpaca-data`, account id filled
   in at deploy time. No secrets in the file.
2. Ben (or an agent with Ben's go-ahead) runs
   `wrangler deploy`, then `wrangler secret put READ_TOKEN`
   with a freshly generated token.
3. Ben card-provisions the same token to Primary and Data.
4. Verify: `/v1/health` 200 without auth; `/v1/list` 401
   without token, 200 with; a key outside the allowlist 403.

Until then, `worker.js` is a reference implementation kept in
sync with `openapi.yaml`, tested offline against a mock bucket.
