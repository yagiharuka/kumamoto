const REPOSITORY = "yagiharuka/kumamoto";
const WORKFLOW_FILE = "update.yml";
const ALLOWED_ORIGIN = "https://yagiharuka.github.io";
const BUTTON_COOLDOWN_SECONDS = 120;
const RSS_MAX_BYTES = 6 * 1024 * 1024;
const RSS_MAX_QUERY_LENGTH = 2000;

function corsHeaders(origin) {
  return {
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Max-Age": "86400",
    Vary: "Origin",
  };
}

function jsonResponse(body, status = 200, headers = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...headers,
    },
  });
}

async function dispatchWorkflow(env, { trigger }) {
  if (!env.GITHUB_TOKEN) {
    throw new Error("GITHUB_TOKEN is not configured");
  }

  const response = await fetch(
    `https://api.github.com/repos/${REPOSITORY}/actions/workflows/${WORKFLOW_FILE}/dispatches`,
    {
      method: "POST",
      headers: {
        Accept: "application/vnd.github+json",
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        "Content-Type": "application/json",
        "User-Agent": "chitose-news-trigger",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body: JSON.stringify({
        ref: "main",
        inputs: {
          trigger,
        },
      }),
    },
  );

  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`GitHub dispatch failed (${response.status}): ${detail}`);
  }
}

async function getCooldown(request) {
  const cache = caches.default;
  const key = new Request(new URL("/__button-cooldown", request.url), {
    method: "GET",
  });
  return { cache, key, response: await cache.match(key) };
}

async function handleButtonRequest(request, env) {
  const origin = request.headers.get("Origin");
  if (origin !== ALLOWED_ORIGIN) {
    return jsonResponse({ error: "Origin not allowed" }, 403);
  }

  const headers = corsHeaders(origin);
  const cooldown = await getCooldown(request);
  if (cooldown.response) {
    return jsonResponse(
      {
        accepted: false,
        error: "A refresh was requested recently",
        retry_after: BUTTON_COOLDOWN_SECONDS,
      },
      429,
      { ...headers, "Retry-After": String(BUTTON_COOLDOWN_SECONDS) },
    );
  }

  await dispatchWorkflow(env, { trigger: "website" });

  await cooldown.cache.put(
    cooldown.key,
    new Response("1", {
      headers: {
        "Cache-Control": `public, max-age=${BUTTON_COOLDOWN_SECONDS}`,
      },
    }),
  );

  return jsonResponse({ accepted: true }, 202, headers);
}

// The relay accepts only Google News search queries from our collector.
async function handleRssRequest(request, env) {
  if (!env.GITHUB_TOKEN) {
    return jsonResponse({ error: "RSS relay is not configured" }, 503);
  }
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(env.GITHUB_TOKEN));
  const expected = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
  const supplied = request.headers.get("Authorization") || "";
  const wanted = "Bearer " + expected;
  let mismatch = supplied.length ^ wanted.length;
  for (let i = 0; i < wanted.length; i++) {
    mismatch |= wanted.charCodeAt(i) ^ (supplied.charCodeAt(i) || 0);
  }
  if (mismatch !== 0) {
    return jsonResponse({ error: "Unauthorized" }, 401);
  }
  const url = new URL(request.url);
  const query = url.searchParams.get("q");
  if (!query || query.length > RSS_MAX_QUERY_LENGTH || !/ちとせ|CHITOSE/i.test(query)) {
    return jsonResponse({ error: "Invalid news query" }, 400);
  }
  const upstream = new URL("https://news.google.com/rss/search");
  upstream.search = new URLSearchParams({ q: query, hl: "ja", gl: "JP", ceid: "JP:ja" }).toString();
  const response = await fetch(upstream, {
    headers: {
      Accept: "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8",
      "User-Agent": "ChitoseNewsWatch/1.0 (+https://github.com/yagiharuka/kumamoto)",
    },
    redirect: "error",
    signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) {
    return jsonResponse({ error: "Google News RSS unavailable", upstream_status: response.status }, response.status);
  }
  if (!response.body || Number(response.headers.get("Content-Length")) > RSS_MAX_BYTES) {
    return jsonResponse({ error: "RSS response unavailable or too large" }, 502);
  }
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > RSS_MAX_BYTES) {
      await reader.cancel();
      return jsonResponse({ error: "RSS response too large" }, 502);
    }
    chunks.push(value);
  }
  return new Response(new Blob(chunks), {
    headers: { "Content-Type": "application/rss+xml; charset=utf-8", "Cache-Control": "no-store" },
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const origin = request.headers.get("Origin");

    if (request.method === "OPTIONS") {
      if (origin !== ALLOWED_ORIGIN) {
        return new Response(null, { status: 403 });
      }
      return new Response(null, { status: 204, headers: corsHeaders(origin) });
    }

    if (request.method === "GET" && url.pathname === "/health") {
      return jsonResponse({ ok: true, service: "chitose-news-trigger" });
    }

    if (request.method === "GET" && url.pathname === "/api/rss") {
      try {
        return await handleRssRequest(request, env);
      } catch (error) {
        console.error("RSS relay failed", String(error));
        return jsonResponse({ error: "RSS relay unavailable" }, 502);
      }
    }

    if (request.method === "POST" && url.pathname === "/api/refresh") {
      try {
        return await handleButtonRequest(request, env);
      } catch (error) {
        console.error(error);
        return jsonResponse(
          { accepted: false, error: "Unable to start refresh" },
          502,
          origin === ALLOWED_ORIGIN ? corsHeaders(origin) : {},
        );
      }
    }

    return jsonResponse({ error: "Not found" }, 404);
  },

  async scheduled(controller, env, ctx) {
    ctx.waitUntil(
      dispatchWorkflow(env, {
        trigger: "cloudflare-cron",
      }),
    );
  },
};
