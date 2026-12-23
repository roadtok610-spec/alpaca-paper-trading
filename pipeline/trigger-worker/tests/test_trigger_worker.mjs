// Offline tests for the trigger Worker in ../worker.js.
// Run: node pipeline/trigger-worker/tests/test_trigger_worker.mjs
import test from "node:test";
import assert from "node:assert/strict";
import worker, { dispatchIngest } from "../worker.js";

const DISPATCH_URL =
  "https://api.github.com/repos/roadtok610-spec/alpaca-paper-trading/actions/workflows/pipeline-ingest.yml/dispatches";
const TOKEN = "test-token-xyz";
const env = { GITHUB_TOKEN: TOKEN };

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
