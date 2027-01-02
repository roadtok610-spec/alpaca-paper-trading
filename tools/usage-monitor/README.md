# usage-monitor

Hourly Cloudflare R2 usage monitor for the news-lake transition
(Ben, 2026-12-19). Polls month-to-date R2 usage against the free tier
and posts a one-line status to Slack **#agent-status**, with distinct
alerts at 50 / 80 / 95%. R2 overage bills with no hard cap, so this is
the detection layer of the guardrails; the kill switch is the response
layer (alert-only in v1, see below).

Built as a **Vapor 4** app (Ben: "Make it vapor compatible — I want to
add webhooks to the app later"). v1 runs only the `poll-usage` command
from GitHub Actions; the HTTP server is not run in Actions. Webhook
routes exist as 501 placeholders so real handlers slot in without
restructuring.

## Layout

```
Sources/
  Run/main.swift                  entry point; exit codes (0 / 3 / 2)
  App/
    configure.swift               registers the poll-usage command + routes
    routes.swift
    Controllers/WebhookController.swift   POST /webhooks/{cloudflare,slack} -> 501 TODO
    Commands/PollUsageCommand.swift       `swift run Run poll-usage`
    Models/Usage.swift            pure threshold/percentage/formatting logic
    Models/CloudflareGraphQL.swift        GraphQL shapes + fixture shape
    Services/CloudflareUsageService.swift GraphQL poll (read-only token)
    Services/SlackService.swift           chat.postMessage to #agent-status
    Services/KillSwitch.swift             interface; alert-only stub in v1
Tests/AppTests/                   logic tests + webhook 501 tests (XCTVapor)
Fixtures/sample-usage.json        dry-run fixture
```

## How usage is read

Cloudflare GraphQL Analytics API
(<https://developers.cloudflare.com/r2/platform/metrics-analytics/>,
checked 2026-12-19): `r2OperationsAdaptiveGroups` (sum of requests by
`actionType`) and `r2StorageAdaptiveGroups` (latest payload + metadata
per bucket), both filtered by `accountTag`, month-to-date UTC.
Operations are classified Class A / Class B / free per the R2 pricing
docs (<https://developers.cloudflare.com/r2/pricing/>); unknown action
types count as Class A (worst case) and are named in the status line.

Free-tier limits (Standard storage, monthly): 10 GB-month storage,
1M Class A ops, 10M Class B ops. Storage is treated as 10×10^9 bytes;
if Cloudflare meters GiB this alerts ~7% early, the safe direction.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Below 95% (routine status / 50% / 80% alert posted) |
| 3 | >=95% of some metric, after reporting — Actions run fails visibly |
| 2 | Error (missing env, API/Slack failure) |

## Setup (Ben, after the Cloudflare account exists)

The workflow is **inert until secrets exist**: with no
`CLOUDFLARE_API_TOKEN` secret the hourly job exits neutral with a
notice instead of failing. To switch it on, add GitHub Actions secrets
(repo Settings → Secrets and variables → Actions), values via secure
capture only — never Slack/chat:

| Secret | Value |
|---|---|
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account ID (the `accountTag`) |
| `CLOUDFLARE_API_TOKEN` | API token, **read-only analytics scope only**, separate from ingest/anchor tokens — it must never be able to write the lake |
| `SLACK_BOT_TOKEN` | Slack bot token with `chat:write` |
| `SLACK_CHANNEL_ID` | Optional; defaults to #agent-status (`C0CU26CE01Z`) |

Token scope note: create the Cloudflare token with account analytics
read permission only (no R2 write, no zone edit). Verify the exact
permission name in the dashboard at creation time and record it here.

## Run locally

```sh
cd tools/usage-monitor

# Dry run against the fixture (no account, no secrets, prints the line):
swift run Run poll-usage --fixture Fixtures/sample-usage.json

# Real poll (needs the env vars above exported):
swift run Run poll-usage

# HTTP server (webhook placeholders only, for now):
swift run Run serve --hostname 127.0.0.1 --port 8080
curl -i -X POST http://127.0.0.1:8080/webhooks/cloudflare   # 501

swift test
```

## Adding a webhook later

1. Implement the handler in `Controllers/WebhookController.swift`
   (replace the 501), keeping signature verification first.
2. Planned env vars (not read yet): `CLOUDFLARE_WEBHOOK_SECRET`,
   `SLACK_SIGNING_SECRET`. Add them as Actions/hosting secrets, never
   in code.
3. Add XCTVapor tests next to `Tests/AppTests/WebhookTests.swift`.
4. Hosting the server somewhere always-on is a separate decision;
   Actions only runs the hourly command.

## Kill switch

`Services/KillSwitch.swift` is an interface with an alert-only stub —
the v1 stage of the settled design. Ben's 2026-12-19 guardrail
addendum settles the direction: alerts at 50/80/95%, auto-trip at 95%.
At >=95% v1 reports and exits 3 but trips nothing yet, because the
narrowly-scoped credential that can only flip the flag does not exist
until the Cloudflare account does. Next stage: auto-trip flips the
repo-committed flag + mirrored R2 object that ingest runs check at
startup, gated on `KILL_SWITCH_MODE=auto-trip`. Resume is
Primary-or-Ben only.
