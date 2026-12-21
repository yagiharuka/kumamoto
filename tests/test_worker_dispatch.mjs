import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("../cloudflare-worker/src/index.js", import.meta.url), "utf8");
const { default: worker } = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);

test("scheduled and website dispatches only send supported workflow inputs", async () => {
  const originalFetch = globalThis.fetch;
  const originalCaches = globalThis.caches;
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options });
    return new Response(null, { status: 204 });
  };
  globalThis.caches = { default: { match: async () => undefined, put: async () => {} } };
  try {
    const env = { GITHUB_TOKEN: "test-token" };
    let pending;
    await worker.scheduled({}, env, { waitUntil: (promise) => { pending = promise; } });
    await pending;
    const response = await worker.fetch(new Request("https://worker.example/api/refresh", {
      method: "POST",
      headers: { Origin: "https://yagiharuka.github.io" },
    }), env);
    assert.equal(response.status, 202);
    assert.equal(requests.length, 2);
    for (const [index, trigger] of ["cloudflare-cron", "website"].entries()) {
      assert.equal(requests[index].options.method, "POST");
      assert.deepEqual(JSON.parse(requests[index].options.body), {
        ref: "main", inputs: { trigger },
      });
    }
    const workflow = await readFile(new URL("../.github/workflows/update.yml", import.meta.url), "utf8");
    assert.match(workflow, /inputs:\s+trigger:/);
    assert.doesNotMatch(source, /send_email|sendEmail/);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.caches = originalCaches;
  }
});

test("RSS relay rejects unauthenticated queries and restricts upstream", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  const env = { GITHUB_TOKEN: "test-token" };
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(env.GITHUB_TOKEN));
  const auth = "Bearer " + Buffer.from(digest).toString("hex");
  const endpoint = "https://worker.example/api/rss";
  globalThis.fetch = async (url, options) => {
    requests.push({ url: String(url), options });
    return new Response("<rss><channel /></rss>");
  };
  try {
    assert.equal((await worker.fetch(new Request(endpoint + "?q=CHITOSE"), env)).status, 401);
    assert.equal((await worker.fetch(new Request(endpoint + "?q=unrelated", {
      headers: { Authorization: auth },
    }), env)).status, 400);
    assert.equal(requests.length, 0);
    const response = await worker.fetch(new Request(endpoint + "?q=CHITOSE&url=https://example.com", {
      headers: { Authorization: auth },
    }), env);
    assert.equal(response.status, 200);
    assert.equal(await response.text(), "<rss><channel /></rss>");
    assert.equal(requests.length, 1);
    const upstream = new URL(requests[0].url);
    assert.equal(upstream.origin + upstream.pathname, "https://news.google.com/rss/search");
    assert.equal(upstream.searchParams.get("q"), "CHITOSE");
    assert.equal(upstream.searchParams.has("url"), false);
    assert.equal(requests[0].options.headers.Authorization, undefined);
    assert.equal(requests[0].options.redirect, "error");
    globalThis.fetch = async () => new Response("Unavailable", { status: 503 });
    const failure = await worker.fetch(new Request(endpoint + "?q=CHITOSE", {
      headers: { Authorization: auth },
    }), env);
    assert.equal(failure.status, 503);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
