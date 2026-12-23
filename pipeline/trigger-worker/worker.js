// Cloudflare Cron Trigger Worker for the Alpaca news pipeline.
// One job only: every 15 minutes, POST a workflow_dispatch to the
// GitHub Actions ingest workflow. All ingest compute (fetch, parse,
// dedupe, normalize, manifest) stays in GitHub Actions; this Worker
// never fetches news, never parses, never touches R2.
// Binding: env.GITHUB_TOKEN (Worker secret, fine-grained token with
// actions:write scoped to this repo only). Optional second secret:
// env.SLACK_WEBHOOK_URL (Slack incoming-webhook URL for #agent-status,
// set by Ben; when unset, failure reporting is skipped silently).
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

// Best-effort failure report to Slack #agent-status, so a failed
// dispatch is readable without anyone pasting Worker logs. The
// webhook URL is a Worker secret (env.SLACK_WEBHOOK_URL); when it
// is unset or empty this is a silent no-op. This never throws:
// a Slack failure (network, non-2xx, timeout) is swallowed, so it
// can never mask or replace the dispatch error. The message names
// the Worker, the tick time, the dispatch target, and the GitHub
// failure — never the GITHUB_TOKEN value and never the webhook URL
// itself.
export async function notifySlackFailure(env, message, fetchFn = fetch) {
  const url = env.SLACK_WEBHOOK_URL;
  if (typeof url !== "string" || url.length === 0) return false;
  try {
    const init = {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text:
          `${WORKER_NAME}: dispatch failed at ${new Date().toISOString()} — ` +
          `pipeline-ingest.yml, ref main, mode dry-run — ${message}`,
      }),
    };
    if (typeof AbortSignal?.timeout === "function") {
      init.signal = AbortSignal.timeout(10000);
    }
    await fetchFn(url, init);
    return true;
  } catch {
    return false;
  }
}

// Dispatch one dry-run ingest tick. Success is HTTP 204 (GitHub's
// dispatch endpoint returns no body). Any non-2xx response throws,
// so a failed POST surfaces in Worker logs/metrics for the
// heartbeat/alert pin. The token value is never logged and never
// appears in a thrown error. Before throwing, a failed dispatch is
// also reported to Slack when SLACK_WEBHOOK_URL is configured.
export async function dispatchIngest(env, fetchFn = fetch) {
  if (typeof env.GITHUB_TOKEN !== "string" || env.GITHUB_TOKEN.length === 0) {
    throw new Error("dispatch failed: GITHUB_TOKEN is not configured");
  }
  const res = await fetchFn(DISPATCH_URL, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref: "main", inputs: { mode: "dry-run" } }),
  });
  if (res.status < 200 || res.status >= 300) {
    const message = `dispatch failed: GitHub API returned ${res.status}${await errorDetail(res)}`;
    await notifySlackFailure(env, message, fetchFn);
    throw new Error(message);
  }
  return res;
}

export default {
  async scheduled(_event, env, _ctx) {
    await dispatchIngest(env);
  },
  fetch() {
    // No HTTP dispatch path: a web request must never trigger a run.
    return new Response(
      "method not allowed: this Worker only dispatches on its cron trigger\n",
      { status: 405, headers: { "content-type": "text/plain" } },
    );
  },
};
