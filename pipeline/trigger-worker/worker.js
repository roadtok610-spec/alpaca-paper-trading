// Cloudflare Cron Trigger Worker for the Alpaca news pipeline.
// One job only: every 15 minutes, POST a workflow_dispatch to the
// GitHub Actions ingest workflow. All ingest compute (fetch, parse,
// dedupe, normalize, manifest) stays in GitHub Actions; this Worker
// never fetches news, never parses, never touches R2.
// Binding: env.GITHUB_TOKEN (Worker secret, fine-grained token with
// actions:write scoped to this repo only). No other bindings.

const DISPATCH_URL =
  "https://api.github.com/repos/roadtok610-spec/alpaca-paper-trading/actions/workflows/pipeline-ingest.yml/dispatches";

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
    throw new Error(`dispatch failed: GitHub API returned ${res.status}`);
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
