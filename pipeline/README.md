# pipeline/

Everything pertaining to the news pipeline lives here (Ben, Dec 20,
2026): ingestion, normalization handoff, storage, and the guardrails
around them. Design source of truth is the ingestion design doc
(Draft v1.2) in the shared Drive; this folder is where the build
lands once Ben gives the go-ahead. Nothing here touches live trading
rules, and nothing here spends money: free tiers only, Standard
storage class only.

## Test layer (current contents)

- `mock_r2.py` — a local, dependency-free mock of the Cloudflare R2
  surface the pipeline design uses: `put_object` / `get_object` /
  `head_object` / `list_objects(prefix)` / `delete_object`, in-memory
  with optional filesystem backing. It mirrors the design's
  accounting semantics so guardrail behaviour is testable offline,
  before any Cloudflare account exists:
  - **Attempts-counting caps:** post-auth Put failures count as
    Class A attempts; auth-style failures are unbilled. Class A =
    writes/lists (put/list), Class B = reads (get/head), deletes
    are free.
  - **Storage-class guard:** Standard only; Infrequent Access is
    rejected (it breaks the $0 rule at design volume).
  - **Byte accounting:** exact stored bytes / object count, shaped
    like the usage monitor's inputs via `usage()`.
  - **Kill switch:** flag object with fail-closed reads — an
    unreadable or malformed flag reads as TRIPPED; only an absent
    flag or an explicit clear reads as clear.
  - **Failure injection:** `fail_next_puts(n)`,
    `fail_next_puts_auth(n)`, `set_kill_switch_unreadable()` for
    rehearsing cap-hit, auth-outage, and kill-switch drills.
- `tests/test_mock_r2.py` — offline unittest suite for the mock.

## Running the tests

From the repo root:

```bash
python3 -m unittest discover -s pipeline/tests -v
```

No network, no credentials. Pipeline code developed against the
mock should keep its R2 access behind a thin interface with the
same method shapes, so swapping the mock for the real client is a
constructor change, not a rewrite.

## Read API + curated write (deployed)

- `read-api/` — REST schema (OpenAPI 3.1) + Cloudflare Worker
  for agent access to the R2 bucket `paper-alpaca-data` via
  bearer tokens. Agents cannot hold S3 key pairs; the Worker
  reads R2 natively and serves only `raw/`, `normalized/`,
  `manifests/`, `curated/` (READ_TOKEN). Narrow write routes
  under `curated/` (WRITE_TOKEN, Data only): create-only PUT
  carries Data's editorial briefs
  (`curated/YYYY-MM-DD/brief.v<N>.json`, corrections increment
  N; `GET /v1/curated/latest` resolves the current one), batch
  PUT writes up to 50 objects with per-item results, and
  DELETE (single exact key, If-Match + key-echo confirmation)
  prunes briefs older than ~2 months / undoes mistakes. Deployed
  Dec 21, 2026 via Workers Builds. See `read-api/README.md`.
