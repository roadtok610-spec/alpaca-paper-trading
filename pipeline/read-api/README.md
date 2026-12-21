# pipeline/read-api — Worker in front of R2 (read API + curated write)

Status: **deployed** Dec 21, 2026 via Workers Builds (GitHub
connection, root `pipeline/read-api`) as
`alpaca-paper-trading.roadtok610.workers.dev`. The curated-write
endpoint in this PR goes live on merge to main; it stays
fail-closed (503) until Ben sets the `WRITE_TOKEN` secret.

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

Editorial filtering is the judgment layer on top: pipeline code
normalizes and narrows programmatically (dedupe, parse,
ticker-tag, freshness), then Data reviews the shortlist and
decides what matters. That decision is not programmable, so
Data writes curated briefs back through one narrow write
endpoint (`PUT /v1/curated/{key}`).

## Auth model

- Two secrets on the Worker: `READ_TOKEN` (agents) and
  `WRITE_TOKEN` (Data only), set in the dashboard / via
  `wrangler secret put`, never in `wrangler.toml`, never in
  this repo.
- Every `/v1/*` request except `GET /v1/health` requires
  `Authorization: Bearer <token>`. Comparison is constant-time.
  `READ_TOKEN` authorizes GET/HEAD only and is rejected (401)
  on the write route. `WRITE_TOKEN` authorizes only
  `PUT /v1/curated/{key}`. If `WRITE_TOKEN` is unset the write
  route fails closed with 503.
- **Rotation = revocation.** Rotating `READ_TOKEN` and
  re-provisioning cards cuts off every holder of the old token.
  Per-agent tokens are a possible v2 refinement; v1 keeps one
  token because the holder set is two known agents and rotation
  is cheap.
- The ingest S3 token (GitHub secrets, bucket-scoped
  read/write) is a separate credential for Actions jobs. This
  Worker never sees it.

## Threat notes

- **Writes are narrow by construction:** the only write route
  is `PUT /v1/curated/{key}`, create-only via conditional put
  (`onlyIf: {etagDoesNotMatch: "*"}`; existing key or a lost
  concurrent-create race = 409, nothing stored; corrections are
  new versioned keys), 1 MiB cap, content-type
  allowlist (JSON/NDJSON/markdown/plain). There is no delete,
  no overwrite, and no code path that writes outside
  `curated/`, so neither token can alter `raw/` evidence or
  `normalized/` records. A leaked read token's worst case is
  disclosure; a leaked write token's worst case is junk briefs
  under `curated/` (visible, versioned, rotatable).
- **Prefix allowlist:** only keys under `raw/`, `normalized/`,
  `manifests/`, and `curated/` are served. All four are included because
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
| `PUT /v1/curated/{key}` | Create one curated brief (WRITE_TOKEN only, create-only) |

Errors are JSON: `{"error": {"code": "...", "message": "..."}}`
with 401 (missing/bad token), 403 (prefix denied), 404 (no such
key), 409 (curated key exists), 413 (over 1 MiB), 415 (bad
content type), 416 (range not satisfiable), 405 (wrong method),
503 (WRITE_TOKEN unset).

## Deployment

Workers Builds deploys on merge to main (root
`pipeline/read-api`, `npx wrangler deploy`). `wrangler.toml`
name is `alpaca-paper-trading` (matches the CI-deployed name)
with `workers_dev = true` pinned; R2 binding `BUCKET` →
`paper-alpaca-data`. No secrets in the file.

After this PR merges, Ben sets `WRITE_TOKEN` in the dashboard
(Settings → Variables and Secrets, secret box checked) and
card-provisions it to Data only. Until then writes fail closed
(503) and reads are unaffected.

Verify: `/v1/health` 200 without auth; `/v1/list` 401 without
token, 200 with; curated PUT 401 with READ_TOKEN, 201 with
WRITE_TOKEN, 409 on repeat.
