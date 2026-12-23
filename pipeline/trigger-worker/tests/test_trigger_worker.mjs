// Offline tests for the trigger Worker in ../worker.js.
// Run: node pipeline/trigger-worker/tests/test_trigger_worker.mjs
import test from "node:test";
import assert from "node:assert/strict";
import worker, { dispatchIngest } from "../worker.js";

const DISPATCH_URL =
  "https://api.github.com/repos/roadtok610-spec/alpaca-paper-trading/actions/workflows/pipeline-ingest.yml/dispatches";
const TOKEN = "test-token-xyz";
const WEBHOOK = "https://hooks.slack.com/services/T000/B000/secret-hook-xyz";
const BOT_TOKEN = "xoxb-test-bot-token-xyz";
const CHANNEL_ID = "C0CU26CE01Z";
const SLACK_API_URL = "https://slack.com/api/chat.postMessage";
const env = { GITHUB_TOKEN: TOKEN };
const envWithSlack = { GITHUB_TOKEN: TOKEN, SLACK_WEBHOOK_URL: WEBHOOK };
const envWithBot = { GITHUB_TOKEN: TOKEN, SLACK_BOT_TOKEN: BOT_TOKEN };
const envWithBoth = {
  GITHUB_TOKEN: TOKEN,
  SLACK_BOT_TOKEN: BOT_TOKEN,
  SLACK_WEBHOOK_URL: WEBHOOK,
};

// Mock fetch that records the request and answers with the given
// status and body, as GitHub's dispatch endpoint does on success
// (204, no body) and on failure (a JSON error body with a message).
function mockFetch(status = 204, body = "") {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, init });
    return { status, ok: status >= 200 && status < 300, text: async () => body };
  };
  fn.calls = calls;
  return fn;
}

// Mock fetch that answers the dispatch URL with the given status/body
// and answers any other URL (the Slack webhook) with slackStatus, or
// throws when slackThrows is set — so the Slack call can be observed
// separately from the dispatch call.
function mockFetchWithSlack(
  dispatchStatus,
  dispatchBody,
  { slackStatus = 200, slackThrows = false, slackBody = "" } = {},
) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, init });
    if (url === DISPATCH_URL) {
      return {
        status: dispatchStatus,
        ok: dispatchStatus >= 200 && dispatchStatus < 300,
        text: async () => dispatchBody,
      };
    }
    if (slackThrows) throw new Error("slack unreachable");
    return {
      status: slackStatus,
      ok: slackStatus >= 200 && slackStatus < 300,
      text: async () => slackBody,
    };
  };
  fn.calls = calls;
  return fn;
}

const GITHUB_403_BODY = JSON.stringify({
  message: "Resource not accessible by personal access token",
  documentation_url:
    "https://docs.github.com/rest/actions/workflows#create-a-workflow-dispatch-event",
});

test("dispatch posts workflow_dispatch, dry-run, ref main", async () => {
  const fetchFn = mockFetch(204);
  const res = await dispatchIngest(env, fetchFn);
  assert.equal(res.status, 204);
  assert.equal(fetchFn.calls.length, 1);
  const { url, init } = fetchFn.calls[0];
  assert.equal(url, DISPATCH_URL);
  assert.equal(init.method, "POST");
  assert.equal(init.headers.Authorization, `Bearer ${TOKEN}`);
  assert.equal(init.headers.Accept, "application/vnd.github+json");
  assert.equal(init.headers["X-GitHub-Api-Version"], "2022-11-28");
  assert.deepEqual(JSON.parse(init.body), {
    ref: "main",
    inputs: { mode: "dry-run" },
  });
});

// GitHub returns 403 "Request forbidden by administrative rules.
// Please make sure your request has a User-Agent header" when the
// dispatch fetch carries no User-Agent (Health Bot #agent-status
// post 00:00 MST Dec 23, 2026 — the token permissions were never
// the problem). Pin the header here.
test("dispatch fetch sends a User-Agent header (GitHub requires one)", async () => {
  const fetchFn = mockFetch(204);
  await dispatchIngest(env, fetchFn);
  assert.equal(fetchFn.calls.length, 1);
  assert.equal(
    fetchFn.calls[0].init.headers["User-Agent"],
    "alpaca-paper-trading-cloudflare-trigger",
  );
});

test("non-2xx dispatch throws without echoing the token", async () => {
  const fetchFn = mockFetch(403);
  await assert.rejects(
    () => dispatchIngest(env, fetchFn),
    (err) => {
      assert.match(err.message, /dispatch failed/);
      assert.equal(err.message.includes(TOKEN), false);
      return true;
    },
  );
});

test("403 surfaces GitHub's error message and never the token", async () => {
  const body = JSON.stringify({
    message: "Resource not accessible by personal access token",
    documentation_url: "https://docs.github.com/rest/actions/workflows#create-a-workflow-dispatch-event",
  });
  const fetchFn = mockFetch(403, body);
  await assert.rejects(
    () => dispatchIngest(env, fetchFn),
    (err) => {
      assert.match(err.message, /GitHub API returned 403/);
      assert.match(err.message, /Resource not accessible by personal access token/);
      assert.equal(err.message.includes(TOKEN), false);
      return true;
    },
  );
});

test("empty-body non-2xx still throws with the status only", async () => {
  const fetchFn = mockFetch(500, "");
  await assert.rejects(
    () => dispatchIngest(env, fetchFn),
    (err) => {
      assert.match(err.message, /GitHub API returned 500/);
      assert.equal(err.message.includes(TOKEN), false);
      return true;
    },
  );
});

test("non-JSON error body surfaces raw text, bounded", async () => {
  const fetchFn = mockFetch(502, "Bad Gateway");
  await assert.rejects(
    () => dispatchIngest(env, fetchFn),
    (err) => {
      assert.match(err.message, /GitHub API returned 502: Bad Gateway/);
      assert.equal(err.message.includes(TOKEN), false);
      return true;
    },
  );
});

test("failed dispatch reports to Slack and still throws the dispatch error", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY);
  await assert.rejects(
    () => dispatchIngest(envWithSlack, fetchFn),
    (err) => {
      assert.match(err.message, /GitHub API returned 403/);
      assert.match(err.message, /Resource not accessible by personal access token/);
      assert.equal(err.message.includes(TOKEN), false);
      assert.equal(err.message.includes(WEBHOOK), false);
      return true;
    },
  );
  assert.equal(fetchFn.calls.length, 2);
  const slackCall = fetchFn.calls[1];
  assert.equal(slackCall.url, WEBHOOK);
  assert.equal(slackCall.init.method, "POST");
  assert.equal(slackCall.init.headers["Content-Type"], "application/json");
  const text = JSON.parse(slackCall.init.body).text;
  assert.match(text, /alpaca-paper-trading-cloudflare-trigger/);
  assert.match(text, /pipeline-ingest\.yml/);
  assert.match(text, /ref main/);
  assert.match(text, /mode dry-run/);
  assert.match(text, /403/);
  assert.match(text, /Resource not accessible by personal access token/);
  assert.equal(text.includes(TOKEN), false);
  assert.equal(text.includes(WEBHOOK), false);
});

test("bot token posts via chat.postMessage and still throws the dispatch error", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY);
  await assert.rejects(
    () => dispatchIngest(envWithBot, fetchFn),
    (err) => {
      assert.match(err.message, /GitHub API returned 403/);
      assert.match(err.message, /Resource not accessible by personal access token/);
      assert.equal(err.message.includes(TOKEN), false);
      assert.equal(err.message.includes(BOT_TOKEN), false);
      assert.equal(err.message.includes(WEBHOOK), false);
      return true;
    },
  );
  assert.equal(fetchFn.calls.length, 2);
  const slackCall = fetchFn.calls[1];
  assert.equal(slackCall.url, SLACK_API_URL);
  assert.equal(slackCall.init.method, "POST");
  assert.equal(slackCall.init.headers.Authorization, `Bearer ${BOT_TOKEN}`);
  assert.equal(slackCall.init.headers["Content-Type"], "application/json");
  const body = JSON.parse(slackCall.init.body);
  assert.equal(body.channel, CHANNEL_ID);
  assert.match(body.text, /alpaca-paper-trading-cloudflare-trigger/);
  assert.match(body.text, /pipeline-ingest\.yml/);
  assert.match(body.text, /403/);
  assert.match(body.text, /Resource not accessible by personal access token/);
  assert.equal(body.text.includes(TOKEN), false);
  assert.equal(body.text.includes(BOT_TOKEN), false);
  assert.equal(body.text.includes(WEBHOOK), false);
});

test("bot token wins over the webhook when both are set", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY);
  await assert.rejects(
    () => dispatchIngest(envWithBoth, fetchFn),
    /GitHub API returned 403/,
  );
  assert.equal(fetchFn.calls.length, 2);
  assert.equal(fetchFn.calls[1].url, SLACK_API_URL);
  assert.equal(
    fetchFn.calls.some((c) => c.url === WEBHOOK),
    false,
  );
});

test("SLACK_CHANNEL_ID overrides the default #agent-status channel", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY);
  const envCustom = {
    GITHUB_TOKEN: TOKEN,
    SLACK_BOT_TOKEN: BOT_TOKEN,
    SLACK_CHANNEL_ID: "C0123456789",
  };
  await assert.rejects(() => dispatchIngest(envCustom, fetchFn), /GitHub API returned 403/);
  assert.equal(fetchFn.calls.length, 2);
  assert.equal(JSON.parse(fetchFn.calls[1].init.body).channel, "C0123456789");
});

test("Slack API ok:false still leaves the dispatch error thrown", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY, {
    slackStatus: 200,
    slackBody: JSON.stringify({ ok: false, error: "channel_not_found" }),
  });
  await assert.rejects(
    () => dispatchIngest(envWithBot, fetchFn),
    /GitHub API returned 403: Resource not accessible by personal access token/,
  );
  assert.equal(fetchFn.calls.length, 2);
  assert.equal(fetchFn.calls[1].url, SLACK_API_URL);
});

test("bot-token Slack failure (non-2xx) does not mask the dispatch error", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY, { slackStatus: 500 });
  await assert.rejects(
    () => dispatchIngest(envWithBot, fetchFn),
    (err) => {
      assert.match(err.message, /GitHub API returned 403/);
      assert.match(err.message, /Resource not accessible by personal access token/);
      return true;
    },
  );
  assert.equal(fetchFn.calls.length, 2);
});

test("failed dispatch without a webhook configured makes no Slack call", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY);
  await assert.rejects(
    () => dispatchIngest(env, fetchFn),
    /GitHub API returned 403/,
  );
  assert.equal(fetchFn.calls.length, 1);
  assert.equal(fetchFn.calls[0].url, DISPATCH_URL);
});

test("a failing Slack post does not mask the dispatch error", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY, { slackStatus: 500 });
  await assert.rejects(
    () => dispatchIngest(envWithSlack, fetchFn),
    (err) => {
      assert.match(err.message, /GitHub API returned 403/);
      assert.match(err.message, /Resource not accessible by personal access token/);
      return true;
    },
  );
  assert.equal(fetchFn.calls.length, 2);
});

test("a throwing Slack post does not mask the dispatch error", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY, { slackThrows: true });
  await assert.rejects(
    () => dispatchIngest(envWithSlack, fetchFn),
    /GitHub API returned 403: Resource not accessible by personal access token/,
  );
  assert.equal(fetchFn.calls.length, 2);
});

test("successful dispatch posts nothing to Slack", async () => {
  const fetchFn = mockFetchWithSlack(204, "");
  const res = await dispatchIngest(envWithSlack, fetchFn);
  assert.equal(res.status, 204);
  assert.equal(fetchFn.calls.length, 1);
  assert.equal(fetchFn.calls[0].url, DISPATCH_URL);
});

test("missing GITHUB_TOKEN throws before any request", async () => {
  const fetchFn = mockFetch(204);
  await assert.rejects(() => dispatchIngest({}, fetchFn), /GITHUB_TOKEN is not configured/);
  assert.equal(fetchFn.calls.length, 0);
});

test("fetch handler returns 405 and never dispatches", async () => {
  const fetchFn = mockFetch(204);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = fetchFn;
  try {
    const res = await worker.fetch(new Request("https://example.workers.dev/"), env);
    assert.equal(res.status, 405);
    assert.equal(await res.text(), "method not allowed: this Worker only dispatches on its cron trigger\n");
    assert.equal(fetchFn.calls.length, 0);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("scheduled handler dispatches once via the cron trigger", async () => {
  const fetchFn = mockFetch(204);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = fetchFn;
  try {
    await worker.scheduled({}, env, {});
    assert.equal(fetchFn.calls.length, 1);
    assert.equal(fetchFn.calls[0].url, DISPATCH_URL);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

// Run the scheduled handler with a controlled global fetch.
async function runScheduled(scheduledEnv, fetchFn) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = fetchFn;
  try {
    await worker.scheduled({}, scheduledEnv, {});
  } finally {
    globalThis.fetch = originalFetch;
  }
}

// Mock fetch that throws on the dispatch URL (a network/DNS
// failure talking to GitHub) and answers any other URL (Slack)
// with slackStatus, or throws when slackThrows is set.
function mockFetchThrowingDispatch({ slackStatus = 200, slackThrows = false } = {}) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, init });
    if (url === DISPATCH_URL) throw new Error("network down");
    if (slackThrows) throw new Error("slack unreachable");
    return {
      status: slackStatus,
      ok: slackStatus >= 200 && slackStatus < 300,
      text: async () => "",
    };
  };
  fn.calls = calls;
  return fn;
}

test("scheduled: missing GITHUB_TOKEN notifies Slack once, naming the secret", async () => {
  const fetchFn = mockFetchWithSlack(204, "");
  await assert.rejects(
    () => runScheduled({ SLACK_BOT_TOKEN: BOT_TOKEN }, fetchFn),
    /GITHUB_TOKEN is not configured/,
  );
  // No dispatch was attempted, so the only call is the Slack post.
  assert.equal(fetchFn.calls.length, 1);
  assert.equal(fetchFn.calls[0].url, SLACK_API_URL);
  const text = JSON.parse(fetchFn.calls[0].init.body).text;
  assert.match(text, /missing GITHUB_TOKEN/);
  assert.equal(text.includes(TOKEN), false);
  assert.equal(text.includes(BOT_TOKEN), false);
  assert.equal(text.includes(WEBHOOK), false);
});

test("scheduled: fetch throwing on dispatch notifies once with the fetch error", async () => {
  const fetchFn = mockFetchThrowingDispatch();
  await assert.rejects(() => runScheduled(envWithBot, fetchFn), /network down/);
  // Dispatch attempt (threw) + exactly one Slack post.
  assert.equal(fetchFn.calls.length, 2);
  const slackCall = fetchFn.calls[1];
  assert.equal(slackCall.url, SLACK_API_URL);
  const text = JSON.parse(slackCall.init.body).text;
  assert.match(text, /GitHub dispatch request failed/);
  assert.match(text, /network down/);
  assert.equal(text.includes(TOKEN), false);
  assert.equal(text.includes(BOT_TOKEN), false);
  assert.equal(text.includes(WEBHOOK), false);
});

test("scheduled: non-2xx dispatch notifies exactly once (no double post)", async () => {
  const fetchFn = mockFetchWithSlack(403, GITHUB_403_BODY);
  await assert.rejects(() => runScheduled(envWithBot, fetchFn), /GitHub API returned 403/);
  assert.equal(fetchFn.calls.length, 2);
  assert.equal(fetchFn.calls.filter((c) => c.url === SLACK_API_URL).length, 1);
});

test("scheduled: successful dispatch posts nothing to Slack", async () => {
  const fetchFn = mockFetchWithSlack(204, "");
  await runScheduled(envWithBot, fetchFn);
  assert.equal(fetchFn.calls.length, 1);
  assert.equal(fetchFn.calls[0].url, DISPATCH_URL);
});

test("scheduled: throwing Slack post on a fetch failure still throws the original error", async () => {
  const fetchFn = mockFetchThrowingDispatch({ slackThrows: true });
  await assert.rejects(() => runScheduled(envWithBot, fetchFn), /network down/);
  assert.equal(fetchFn.calls.length, 2);
  assert.equal(fetchFn.calls[1].url, SLACK_API_URL);
});

test("scheduled: failure with no Slack secret configured makes no Slack call", async () => {
  const fetchFn = mockFetchWithSlack(204, "");
  await assert.rejects(() => runScheduled({}, fetchFn), /GITHUB_TOKEN is not configured/);
  assert.equal(fetchFn.calls.length, 0);
});
