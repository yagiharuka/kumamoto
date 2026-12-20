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
