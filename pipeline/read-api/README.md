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
endpoint (`PUT /v1/curated/{key}`). Briefs are not forever:
Data prunes ones older than ~2 months and undoes mistakes via
`DELETE /v1/curated/{key}`, guarded to be hard to be
destructive with (below).

## Auth model

- Two secrets on the Worker: `READ_TOKEN` (agents) and
  `WRITE_TOKEN` (Data only), set in the dashboard / via
  `wrangler secret put`, never in `wrangler.toml`, never in
  this repo.
- Every `/v1/*` request except `GET /v1/health` requires
  `Authorization: Bearer <token>`. Comparison is constant-time.
  `READ_TOKEN` authorizes GET/HEAD only and is rejected (401)
  on the write routes. `WRITE_TOKEN` authorizes only
  `PUT`/`DELETE /v1/curated/{key}` and
  `PUT /v1/curated/batch`. If `WRITE_TOKEN` is unset
  the write routes fail closed with 503.
- **Rotation = revocation.** Rotating `READ_TOKEN` and
  re-provisioning cards cuts off every holder of the old token.
  Per-agent tokens are a possible v2 refinement; v1 keeps one
  token because the holder set is two known agents and rotation
  is cheap.
- The ingest S3 token (GitHub secrets, bucket-scoped
  read/write) is a separate credential for Actions jobs. This
  Worker never sees it.

## Brief versioning convention

Decided Dec 21, 2026 (Data's suggestion, before the first real
brief): briefs live at `curated/YYYY-MM-DD/brief.v<N>.json`.
PUT stays create-only — there is no conditional overwrite.
A corrected brief increments N (`brief.v2.json`, `brief.v3.json`,
...); the superseded version stays readable until retention
pruning. `GET /v1/curated/latest` resolves the highest version
of the newest date (numeric compare, v10 > v2) and returns its
body with an `X-Curated-Key` header, so readers never list-and-
sort and never guess which file is current. Non-convention keys
under `curated/` are ignored by latest. DELETE is for mistakes
and retention only, not for superseding a brief.

## Threat notes

- **Writes are narrow by construction:** the only write routes
  are under `curated/`. PUT is create-only via conditional put
  (`onlyIf: {etagDoesNotMatch: "*"}`; existing key or a lost
  concurrent-create race = 409, nothing stored; corrections are
  new versioned keys), 1 MiB cap, content-type
  allowlist (JSON/NDJSON/markdown/plain). No overwrite, and no
  code path that writes outside `curated/`, so neither token
  can alter `raw/` evidence or `normalized/` records.
- **Delete is hard to be destructive with:** `DELETE
  /v1/curated/{key}` removes one exact key only — no prefix,
  glob, or bulk delete — and requires two independent
  confirmations: `If-Match` carrying the object's current
  etag (428 missing / 412 mismatch; `*` rejected), proving the
  caller read this exact object, and `X-Confirm-Delete`
  echoing the full key (428/412 likewise). Nonexistent key is
  404. Any age may be deleted, deliberately: mistake-undo
  needs fresh briefs deletable, so there is no minimum-age
  guard — the tradeoff is that protection rests on the double
  confirmation instead. A compromised write token is still
  bounded: one key per call, and each call must know that
  key's current etag (i.e. have read it). Retention guidance:
  Data prunes briefs older than ~2 months. Response is 200
  `{deleted, etag}`, not bare 204, so callers log what went.
  A leaked read token's worst case is disclosure; a leaked
  write token's worst case is junk briefs plus slow,
  one-at-a-time, etag-gated deletion under `curated/`
  (visible, rotatable).
- **Batch write is bounded and non-atomic:** `PUT
  /v1/curated/batch` takes `{items: [{key, content_type, body}]}`
  (key relative under `curated/`, body a UTF-8 string), at most
  50 items and 4 MiB of item bodies; envelope violations write
  nothing (400/413). Items are then put sequentially, each
  create-only, with per-item results (`created` / `conflict` /
  `error`); 200 when all created, 207 otherwise. Earlier
  successes stay when later items fail — no rollback pretense.
  Correction to the original suggestion's premise: batch saves
  HTTP round trips, **not** Class A operations — R2 still bills
  one put per item, so the <=80 puts/run guardrail counts batch
  items individually. If per-article curation ever needs op
  savings, the pattern is one NDJSON object per run, not batch.
- **Latest scan cost:** `GET /v1/curated/latest` lists
  `curated/` (Class A, one op per 1000 keys) up to a 10,000-key
  cap (500 `scan_limit_exceeded` beyond it, prune first).
  ~2-month retention keeps real scans to one page. Same
  full-scan caveat as `/v1/manifests/latest`.
- **Prefix allowlist:** only keys under `raw/`, `normalized/`,
  `manifests/`, `curated/`, and `bodies/` are served. All five are included because
  agent audits need raw-vs-normalized comparison (that is the
  point of the 14-day raw retention window) and manifests are
  the recall-gap record; `bodies/` is included so Data can
  list bodies to verify body deletion (the deletion lifecycle
  verifies by listing, Dec 24, 2026 curation-canary finding).
  Anything else in the bucket — present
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
| `GET /v1/curated/latest` | Current brief by versioning convention (body + `X-Curated-Key`) |
| `PUT /v1/curated/{key}` | Create one curated brief (WRITE_TOKEN only, create-only) |
| `PUT /v1/curated/batch` | Create up to 50 curated objects, per-item results (WRITE_TOKEN only, non-atomic) |
| `DELETE /v1/curated/{key}` | Delete one curated brief (WRITE_TOKEN only, If-Match + X-Confirm-Delete required) |

Errors are JSON: `{"error": {"code": "...", "message": "..."}}`
with 401 (missing/bad token), 403 (prefix denied), 404 (no such
key), 409 (curated key exists), 412/428 (delete confirmation
mismatch/missing), 413 (over 1 MiB), 415 (bad
content type), 416 (range not satisfiable), 405 (wrong method),
503 (WRITE_TOKEN unset). Batch returns 200 (all created) or
207 (per-item conflict/error mix). `latest` and `batch` are
reserved route names, not writable keys.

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
WRITE_TOKEN, 409 on repeat; curated DELETE 428 without
confirmations, 200 with If-Match + X-Confirm-Delete.
