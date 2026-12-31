# pipeline/trigger-worker — Cloudflare Cron Trigger → GitHub Actions

Status: **connected and deployed.** Ben connected Workers Builds
at root `pipeline/trigger-worker` on Dec 22, 2026; the first
deploy (version `b0776e22`) uploaded as
`alpaca-paper-trading-cloudflare-trigger` with the `*/15 * * * *`
schedule attached. The Worker name in `wrangler.toml` did not
match the application name on that first deploy (it shipped as
`alpaca-ingest-trigger`, Cloudflare overrode it) — fixed by the
PR that carries this note. No ticks fire until the `GITHUB_TOKEN`
Worker secret is set (below); until then each cron tick fails
closed with a 401 and dispatches nothing.

## Why this exists

GitHub's own scheduler never fired during the Dec 22, 2026 Phase 2
shadow day (one late fire in 39 intended quarters; cause unknown),
so Ben decided Dec 22 the trigger moves to Cloudflare Cron
Triggers: a Worker clock fires every 15 minutes and POSTs
`workflow_dispatch` to GitHub Actions, which keeps all ingest
compute. This Worker is that clock — nothing more.

## What it does (and does not do)

- On each cron tick it makes exactly one `POST` to GitHub's
  dispatch endpoint for `.github/workflows/pipeline-ingest.yml`,
  `{ref: "main", inputs: {mode: "write"}}`. This is the
  recurring-ingest step (flip runbook §4.5): the workflow fails
  closed `writes_not_enabled` unless `PIPELINE_WRITES_ENABLED`
  is set, so this Worker change must only merge/deploy after
  the first manual write verifies and Ben's go names recurring
  writes — merging it earlier turns q15 ticks into
  `writes_not_enabled` failures while the variable is unset.
- Success is HTTP 204. Any failure that stops a tick — a
  missing `GITHUB_TOKEN` secret, a fetch/network failure
  talking to GitHub, a non-2xx response, or any other
  exception in the scheduled handler — is reported once to
  Slack #agent-status (see below) and then rethrown, so a
  failed tick surfaces in Worker logs/metrics — that is the
  heartbeat / alert pin: a missed dispatch must be visible,
  not silent. A non-2xx thrown error includes GitHub's
  response message (bounded to 500 chars), so the cause is
  visible instead of only the status; the token value never
  appears in it.
- It never fetches news, never parses, never touches R2, and has
  no R2 binding. The ingest workflow stays dispatch-only; its
  own default is dry-run/null writer, and a `mode=write`
  dispatch writes only with `PIPELINE_WRITES_ENABLED` set
  (both gates, runbook §1).
- A plain web request to the Worker returns 405 and dispatches
  nothing: only the cron trigger can start a run.
- Intended-quarter dedupe lives in the ingest run itself
  (unchanged): a late or duplicate dispatch cannot double-count
  a quarter.

## Setup (Ben's steps)

1. Create a fine-grained GitHub token with `actions:write`,
   scoped to `roadtok610-spec/alpaca-paper-trading` only.
2. Store it as a Worker secret — never in this repo:
   `wrangler secret put GITHUB_TOKEN`
3. In Cloudflare, connect Workers Builds to this repo with root
   `pipeline/trigger-worker`, so new commits redeploy/restart the
   Worker. The schedule is `[triggers] crons = ["*/15 * * * *"]`
   in `wrangler.toml`.
4. Rotation = revocation: rotating the token and re-setting the
   secret cuts off the old one. Record each rotation (Data QC pin).

## Failure reporting to Slack

Any failure that stops a tick is also reported to Slack
**#agent-status** (channel `C0CU26CE01Z`), so Pipeline can
read the failure without anyone pasting Worker logs. Covered
failure classes — all through one notification point, so a
failed tick posts exactly once:

- a missing or empty `GITHUB_TOKEN` Worker secret (the post
  names the missing secret; no dispatch is attempted);
- a fetch/network failure talking to GitHub (DNS, connection,
  timeout) — the post carries the fetch error;
- a non-2xx GitHub dispatch response — the post carries the
  status and GitHub's message, as before;
- any other exception inside the scheduled handler.

Two paths, in precedence order — the bot-token path wins when
it is configured:

1. **Bot token (preferred — Ben's Slack app path).** Set the
   Worker secrets `SLACK_BOT_TOKEN` (the app's bot token,
   `xoxb-...`) and, only if a different channel is ever wanted,
   `SLACK_CHANNEL_ID` (defaults to #agent-status,
   `C0CU26CE01Z`). The app needs the `chat:write` scope and
   the bot must be a member of #agent-status, or Slack returns
   `channel_not_found` / `not_in_channel`. The Worker posts via
   `https://slack.com/api/chat.postMessage` with
   `Authorization: Bearer <token>`.
2. **Incoming webhook (fallback).** Set the Worker secret
   `SLACK_WEBHOOK_URL` (`wrangler secret put SLACK_WEBHOOK_URL`)
   — an incoming-webhook URL for #agent-status from the Slack
   app. Used only when no bot token is configured.

Set the secrets with `wrangler secret put <NAME>` — never in
this repo, and never in chat or Slack. The post names the
Worker, the tick time, the dispatch target
(`pipeline-ingest.yml`, ref `main`, mode `write`), the stage
that failed, and the error / GitHub message. It is best-effort
only: if neither secret is set the Worker stays silent, and a
Slack failure (network, non-2xx, an `ok:false` API response,
timeout) never masks the tick error (the original error is
still the one thrown). A successful dispatch posts nothing.
No secret value ever appears in the Slack message or the
thrown error.

**Limitation, stated plainly:** a failure that stops the
Worker deploying at all — a Workers Builds build/deploy
error, a bad `wrangler.toml`, a syntax error that fails the
build — cannot report itself to Slack, because no Worker
code runs in that case. Those surface as Workers Builds
check failures on the pull request and in the Cloudflare
dashboard, not in #agent-status. This reporting covers
runtime failures once the Worker is deployed and the cron
fires.

## Shadow verification (before relying on it)

Per Data's QC pins, Cloudflare ticks were shadow-verified first:
dry-run, a pre-registered pass bar, dedupe kept, and a
heartbeat/alert on Worker POST failure. The GitHub schedule
trigger is already removed (PR #285), so there is nothing to race
with. If verification fails, disconnecting the Worker (or
reverting this directory) stops all ticks — Actions itself has
no schedule to fall back to.

## Tests

Offline, no network, no credentials:

```bash
node pipeline/trigger-worker/tests/test_trigger_worker.mjs
```

The mock fetch pins the dispatch URL, `POST`, `ref: main`,
`inputs: {mode: "write"}`, the Bearer header, 204 success,
non-2xx throwing without echoing the token, missing-token
failing closed before any request, and the fetch handler
returning 405 without dispatching.
