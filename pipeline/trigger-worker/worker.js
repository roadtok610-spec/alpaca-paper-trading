// Cloudflare Cron Trigger Worker for the Alpaca news pipeline.
// One job only: every 15 minutes, POST a workflow_dispatch to the
// GitHub Actions ingest workflow in mode=write (recurring ingest;
// the workflow itself fails closed writes_not_enabled unless
// PIPELINE_WRITES_ENABLED is set, so merging/deploying this
// Worker change is the recurring-writes step — runbook §4.5).
// All ingest compute (fetch, parse,
// dedupe, normalize, manifest) stays in GitHub Actions; this Worker
// never fetches news, never parses, never touches R2.
// Binding: env.GITHUB_TOKEN (Worker secret, fine-grained token with
// actions:write scoped to this repo only). Optional failure-reporting
// secrets, set by Ben: env.SLACK_BOT_TOKEN (Slack app bot token with
// chat:write; the bot must be a member of #agent-status) and
// env.SLACK_CHANNEL_ID (defaults to #agent-status below), or
// env.SLACK_WEBHOOK_URL (Slack incoming-webhook URL for #agent-status).
// When none of these is set, failure reporting is skipped silently.
// No other bindings.

const DISPATCH_URL =
  "https://api.github.com/repos/roadtok610-spec/alpaca-paper-trading/actions/workflows/pipeline-ingest.yml/dispatches";

const MAX_ERROR_BODY_CHARS = 500;

// Read GitHub's error detail out of a failed dispatch response, so
// the thrown error names the cause (e.g. "Resource not accessible
// by personal access token") instead of only the status. GitHub's
// error body is JSON with a `message` field; anything else surfaces
// as bounded raw text. An unreadable or empty body falls back to
// the status-only message. The detail comes from the response body
// only — never from the request headers — so the token value can
// never appear in it.
async function errorDetail(res) {
  try {
    if (typeof res.text !== "function") return "";
    const text = await res.text();
    if (!text) return "";
    try {
      const parsed = JSON.parse(text);
      if (typeof parsed.message === "string" && parsed.message) {
        return `: ${parsed.message.slice(0, MAX_ERROR_BODY_CHARS)}`;
      }
    } catch {
      // Not JSON; fall through to the raw text below.
    }
    return `: ${text.slice(0, MAX_ERROR_BODY_CHARS)}`;
  } catch {
    return "";
  }
}

const WORKER_NAME = "alpaca-paper-trading-cloudflare-trigger";

// Default Slack channel for failure reports: #agent-status.
const DEFAULT_SLACK_CHANNEL_ID = "C0CU26CE01Z";
const SLACK_CHAT_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage";

// Best-effort failure report to Slack #agent-status, so a failed
// tick is readable without anyone pasting Worker logs. Two
// paths, in precedence order — the bot-token path wins when it is
// configured (Ben's Slack app path), otherwise the incoming-webhook
// path is used:
//   1. Bot token: env.SLACK_BOT_TOKEN (Worker secret; the app needs
//      the chat:write scope and the bot must be a member of
//      #agent-status) posts via chat.postMessage to
//      env.SLACK_CHANNEL_ID (default #agent-status, above).
//   2. Webhook: env.SLACK_WEBHOOK_URL (Worker secret) posts to the
//      incoming-webhook URL.
// When neither is set or both are empty this is a silent no-op.
// This never throws: a Slack failure (network, non-2xx, an
// ok:false Slack API response, timeout) is swallowed, so it can
// never mask or replace the tick error. The message names the
// Worker, the tick time, the dispatch target, and the failure —
// never the GITHUB_TOKEN, SLACK_BOT_TOKEN, or webhook URL values.
// It is called for ANY failure that stops a tick (missing secret,
// network failure, non-2xx dispatch, …), not only for a failed
// dispatch response — see reportFailureOnce below. It cannot
// report a failure that stops the Worker deploying at all (a
// build/deploy error): no Worker code runs in that case, and
// those surface as Workers Builds check failures / in the
// Cloudflare dashboard instead.
export async function notifySlackFailure(env, message, fetchFn = fetch) {
  const text =
    `${WORKER_NAME}: dispatch failed at ${new Date().toISOString()} — ` +
    `pipeline-ingest.yml, ref main, mode write — ${message}`;
  const initFor = (headers, body) => {
    const init = { method: "POST", headers, body: JSON.stringify(body) };
    if (typeof AbortSignal?.timeout === "function") {
      init.signal = AbortSignal.timeout(10000);
    }
    return init;
  };
  try {
    if (typeof env.SLACK_BOT_TOKEN === "string" && env.SLACK_BOT_TOKEN.length > 0) {
      const channel =
        typeof env.SLACK_CHANNEL_ID === "string" && env.SLACK_CHANNEL_ID.length > 0
          ? env.SLACK_CHANNEL_ID
          : DEFAULT_SLACK_CHANNEL_ID;
      await fetchFn(
        SLACK_CHAT_POST_MESSAGE_URL,
        initFor(
          {
            Authorization: `Bearer ${env.SLACK_BOT_TOKEN}`,
            "Content-Type": "application/json",
          },
          { channel, text },
        ),
      );
      return true;
    }
    const url = env.SLACK_WEBHOOK_URL;
    if (typeof url !== "string" || url.length === 0) return false;
    await fetchFn(url, initFor({ "Content-Type": "application/json" }, { text }));
    return true;
  } catch {
    return false;
  }
}

// Build the Slack message for a failed tick from the error that
// stopped it, labelled by the stage that failed. The message is
// bounded and built from error text only — never from a secret
// value, which no error in this Worker ever carries.
function notifyMessageFor(err) {
  const detail = String(err?.message ?? err ?? "unknown error").slice(
    0,
    MAX_ERROR_BODY_CHARS,
  );
  if (detail.includes("GITHUB_TOKEN is not configured")) {
    return "dispatch failed: missing GITHUB_TOKEN secret — GitHub dispatch was not attempted";
  }
  if (detail.startsWith("dispatch failed: GitHub API returned")) {
    return detail;
  }
  return `dispatch failed: GitHub dispatch request failed: ${detail}`;
}

// Errors already reported to Slack. Both dispatchIngest (which
// knows the stage that failed) and the scheduled handler (the
// single funnel for anything else that stops the tick) report
// through reportFailureOnce, and this set makes one failed tick
// report exactly once, never twice.
const reportedErrors = new WeakSet();

async function reportFailureOnce(env, err, fetchFn = fetch) {
  if (err && typeof err === "object") {
    if (reportedErrors.has(err)) return;
    reportedErrors.add(err);
  }
  await notifySlackFailure(env, notifyMessageFor(err), fetchFn);
}

// Dispatch one mode=write ingest tick. Success is HTTP 204 (GitHub's
// dispatch endpoint returns no body). Any failure that stops the
// tick — missing GITHUB_TOKEN, a fetch/network throw talking to
// GitHub, a non-2xx response (thrown error carries GitHub's
// message, bounded, via errorDetail), or anything else — is
// reported to Slack exactly once via reportFailureOnce (when
// SLACK_BOT_TOKEN or SLACK_WEBHOOK_URL is configured; bot token
// wins when both are set) and then rethrown, so a failed tick
// still surfaces in Worker logs/metrics for the heartbeat/alert
// pin. The token value is never logged and never appears in a
// thrown error or a Slack message.
export async function dispatchIngest(env, fetchFn = fetch) {
  try {
    if (typeof env.GITHUB_TOKEN !== "string" || env.GITHUB_TOKEN.length === 0) {
      throw new Error("dispatch failed: GITHUB_TOKEN is not configured");
    }
    const res = await fetchFn(DISPATCH_URL, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        // GitHub requires a User-Agent header: without one it
        // returns 403 "Request forbidden by administrative rules.
        // Please make sure your request has a User-Agent header"
        // (Health Bot #agent-status post 00:00 MST Dec 23, 2026 —
        // the token permissions were never the problem). The
        // Workers runtime sends no User-Agent by default, so set
        // it explicitly. Slack posting fetches need none; leave
        // them alone.
        "User-Agent": "alpaca-paper-trading-cloudflare-trigger",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ ref: "main", inputs: { mode: "write" } }),
    });
    if (res.status < 200 || res.status >= 300) {
      throw new Error(
        `dispatch failed: GitHub API returned ${res.status}${await errorDetail(res)}`,
      );
    }
    return res;
  } catch (err) {
    await reportFailureOnce(env, err, fetchFn);
    throw err;
  }
}

export default {
  async scheduled(_event, env, _ctx) {
    try {
      await dispatchIngest(env);
    } catch (err) {
      // dispatchIngest already reported its own failures; this is
      // the single funnel for anything else that stops the tick,
      // and reportFailureOnce dedupes, so one failed tick still
      // notifies exactly once. The original error is rethrown.
      await reportFailureOnce(env, err);
      throw err;
    }
  },
  fetch() {
    // No HTTP dispatch path: a web request must never trigger a run.
    return new Response(
      "method not allowed: this Worker only dispatches on its cron trigger\n",
      { status: 405, headers: { "content-type": "text/plain" } },
    );
  },
};
