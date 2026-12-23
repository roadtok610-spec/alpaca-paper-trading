// Cloudflare Cron Trigger Worker for the Alpaca news pipeline.
// One job only: every 15 minutes, POST a workflow_dispatch to the
// GitHub Actions ingest workflow. All ingest compute (fetch, parse,
// dedupe, normalize, manifest) stays in GitHub Actions; this Worker
// never fetches news, never parses, never touches R2.
// Binding: env.GITHUB_TOKEN (Worker secret, fine-grained token with
// actions:write scoped to this repo only). No other bindings.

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

// Dispatch one dry-run ingest tick. Success is HTTP 204 (GitHub's
// dispatch endpoint returns no body). Any non-2xx response throws,
// so a failed POST surfaces in Worker logs/metrics for the
// heartbeat/alert pin. The token value is never logged and never
// appears in a thrown error.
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
    throw new Error(
      `dispatch failed: GitHub API returned ${res.status}${await errorDetail(res)}`,
    );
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
