// Tests for the PX Mart data-proxy worker (node:test, mocked fetch).
//
// Run: /tmp/opencode/node/bin/node --test workers/pxmart-proxy/test/proxy.test.mjs
// (or `node --test workers/pxmart-proxy/test/proxy.test.mjs` where node exists)

import assert from "node:assert/strict";
import { test } from "node:test";

import workerDefault, * as workerModule from "../src/index.js";

const worker = workerDefault.default ?? workerDefault;
const { checkProxyKey } = workerModule;

const PXMART_TOKEN = "pxmart-server-token-value";
const PROXY_KEY = "proxy-secret-value";
// Deliberately planted in mock upstream error messages: none of these
// strings may ever appear in a worker error response.
const LEAK_TOKEN = "leak-token-FAKE123";
const LEAK_MIDV = "leak-midv-FAKE456";
const LEAK_URL = `https://lovefood.openpoint.com.tw/LoveFood/api/GetNearbyStoreList?token=${LEAK_TOKEN}`;

function assertNoCredentialLeak(text, extraForbidden = []) {
  for (const bad of [LEAK_TOKEN, LEAK_MIDV, LEAK_URL, "lovefood.openpoint.com.tw", ...extraForbidden]) {
    assert.equal(text.includes(bad), false, `response must not contain: ${bad}`);
  }
  assert.equal(text.includes("access_token"), false);
}

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

// Fake upstream router. `overrides.pxmart` may supply a handler returning
// a Response. Any non-PxMart upstream URL is unexpected for this worker.
function installMockFetch(overrides = {}) {
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const target = String(url);
    calls.push({ url: target, init });
    if (target.includes("alb.pxpay.com.tw")) {
      if (overrides.pxmart) return overrides.pxmart(url, init);
      return jsonResponse({ code: 0, result: { store: [{ storeName: "全聯測試" }] } });
    }
    throw new Error(`unexpected upstream fetch: ${target}`);
  };
  return {
    calls,
    restore() {
      globalThis.fetch = original;
    },
  };
}

function makeEnv(overrides = {}) {
  return {
    PROXY_KEY,
    PXMART_TOKEN,
    TOKEN_LIMITER: { limit: async () => ({ success: true }) },
    ...overrides,
  };
}

let ipCounter = 0;
function nextIp() {
  ipCounter += 1;
  return `203.0.113.${ipCounter}`;
}

function proxyRequest(path, { method = "GET", key = PROXY_KEY, body, ip } = {}) {
  const headers = { "CF-Connecting-IP": ip ?? nextIp() };
  if (key !== null) headers["X-Duskdeal-Proxy-Key"] = key;
  const init = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = typeof body === "string" ? body : JSON.stringify(body);
  }
  return new Request(`https://worker.example${path}`, init);
}

// ---------------------------------------------------------------- helpers

test("checkProxyKey: unset key allows, mismatch denies, match allows", () => {
  assert.equal(typeof checkProxyKey, "function");
  const req = (key) =>
    new Request("https://worker.example/proxy/pxmart/store", {
      headers: key === null ? {} : { "X-Duskdeal-Proxy-Key": key },
    });
  assert.equal(checkProxyKey(req(null), {}), true);
  assert.equal(checkProxyKey(req(null), { PROXY_KEY: "" }), true);
  assert.equal(checkProxyKey(req("wrong"), { PROXY_KEY }), false);
  assert.equal(checkProxyKey(req(null), { PROXY_KEY }), false);
  assert.equal(checkProxyKey(req(PROXY_KEY), { PROXY_KEY }), true);
});

// ------------------------------------------------------------------- health

test("GET /health returns {ok:true} without a proxy key", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const res = await worker.fetch(
    new Request("https://worker.example/health"),
    makeEnv(),
  );
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true });
  assert.equal(mock.calls.length, 0);
});

// ------------------------------------------------------------- proxy key 401

test("proxy route rejects a wrong/missing key with 401 when PROXY_KEY is set", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const env = makeEnv();

  const pxWrong = await worker.fetch(
    proxyRequest("/proxy/pxmart/store", { key: "nope" }),
    env,
  );
  assert.equal(pxWrong.status, 401);
  assert.deepEqual(await pxWrong.json(), { error: "invalid_proxy_key" });

  const pxMissing = await worker.fetch(
    proxyRequest("/proxy/pxmart/store", { key: null }),
    env,
  );
  assert.equal(pxMissing.status, 401);

  // Nothing reached an upstream while unauthenticated.
  assert.equal(mock.calls.length, 0);

  // Correct key passes through to the upstream mock.
  const pxOk = await worker.fetch(proxyRequest("/proxy/pxmart/store"), env);
  assert.equal(pxOk.status, 200);
  assert.equal(mock.calls.length, 1);
});

test("proxy route allows requests when PROXY_KEY is not configured (local dev)", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const env = makeEnv({ PROXY_KEY: undefined });
  const res = await worker.fetch(
    proxyRequest("/proxy/pxmart/store", { key: null }),
    env,
  );
  assert.equal(res.status, 200);
});

// ---------------------------------------------------------------- rate limit

test("proxy route honours the rate-limit binding (429, upstream untouched)", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const env = makeEnv({ TOKEN_LIMITER: { limit: async () => ({ success: false }) } });
  const res = await worker.fetch(proxyRequest("/proxy/pxmart/store"), env);
  assert.equal(res.status, 429);
  assert.deepEqual(await res.json(), { error: "rate_limited" });
  assert.equal(mock.calls.length, 0);
});

test("proxy route fails closed (503) when the rate-limit binding is missing", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const env = makeEnv({ TOKEN_LIMITER: undefined });

  const px = await worker.fetch(proxyRequest("/proxy/pxmart/store"), env);
  assert.equal(px.status, 503);
  assert.deepEqual(await px.json(), { error: "rate_limiter_not_configured" });

  // No upstream call on the route.
  assert.equal(mock.calls.length, 0);

  // /health is unaffected by the missing binding.
  const health = await worker.fetch(
    new Request("https://worker.example/health"),
    env,
  );
  assert.equal(health.status, 200);
  assert.deepEqual(await health.json(), { ok: true });
});

test("missing rate-limit binding only falls back with the explicit local-dev opt-in", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());

  // Opt-in set ("1" and "true"): in-isolate fallback limiter applies
  // and the request proceeds.
  for (const value of ["1", "true"]) {
    const env = makeEnv({
      TOKEN_LIMITER: undefined,
      ALLOW_LOCAL_RATE_LIMIT_FALLBACK: value,
    });
    const ok = await worker.fetch(proxyRequest("/proxy/pxmart/store"), env);
    assert.equal(ok.status, 200, JSON.stringify(value));
  }
  assert.equal(mock.calls.length, 2);

  // Any other value is not an opt-in: still fail closed.
  for (const value of ["0", "yes", ""]) {
    const env = makeEnv({
      TOKEN_LIMITER: undefined,
      ALLOW_LOCAL_RATE_LIMIT_FALLBACK: value,
    });
    const res = await worker.fetch(proxyRequest("/proxy/pxmart/store"), env);
    assert.equal(res.status, 503, JSON.stringify(value));
    assert.deepEqual(await res.json(), { error: "rate_limiter_not_configured" });
  }
  assert.equal(mock.calls.length, 2);
});

// -------------------------------------------------------------------- pxmart

test("pxmart route injects the server token header and returns upstream verbatim", async (t) => {
  const payload = { code: 0, message: "ok", result: { store: [{ goodsStock: null }] } };
  const mock = installMockFetch({ pxmart: () => jsonResponse(payload) });
  t.after(() => mock.restore());

  const res = await worker.fetch(proxyRequest("/proxy/pxmart/store"), makeEnv());
  assert.equal(res.status, 200);
  const text = await res.text();
  assert.deepEqual(JSON.parse(text), payload);
  // The server-side token must not leak into the response.
  assert.equal(text.includes(PXMART_TOKEN), false);

  assert.equal(mock.calls.length, 1);
  const [call] = mock.calls;
  assert.equal(call.url, "https://alb.pxpay.com.tw/px-foodmap/app/store");
  assert.equal((call.init.method ?? "GET").toUpperCase(), "GET");
  assert.equal(call.init.headers.token, PXMART_TOKEN);
  assert.equal(call.init.headers["User-Agent"], "PxPay/8.1.5");
  // The caller's proxy key is not forwarded upstream.
  assert.equal(JSON.stringify(call.init.headers).includes(PROXY_KEY), false);
});

test("pxmart route passes through an upstream error status and body", async (t) => {
  const mock = installMockFetch({
    pxmart: () => jsonResponse({ code: 503, message: "upstream down" }, 503),
  });
  t.after(() => mock.restore());
  const res = await worker.fetch(proxyRequest("/proxy/pxmart/store"), makeEnv());
  assert.equal(res.status, 503);
  assert.deepEqual(await res.json(), { code: 503, message: "upstream down" });
});

test("pxmart route returns 500 without calling upstream when PXMART_TOKEN is unset", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const res = await worker.fetch(
    proxyRequest("/proxy/pxmart/store"),
    makeEnv({ PXMART_TOKEN: undefined }),
  );
  assert.equal(res.status, 500);
  assert.equal(mock.calls.length, 0);
});

test("pxmart route rejects non-GET methods with 405", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const res = await worker.fetch(
    proxyRequest("/proxy/pxmart/store", { method: "POST", body: {} }),
    makeEnv(),
  );
  assert.equal(res.status, 405);
  assert.equal(mock.calls.length, 0);
});

test("upstream fetch failure returns a generic 502 with no credential leak (pxmart)", async (t) => {
  const mock = installMockFetch({
    pxmart: () => {
      throw new Error(`fetch failed token=${PXMART_TOKEN} ${LEAK_URL} mid_v=${LEAK_MIDV}`);
    },
  });
  t.after(() => mock.restore());

  const resPx = await worker.fetch(proxyRequest("/proxy/pxmart/store"), makeEnv());
  const textPx = await resPx.text();
  assert.equal(resPx.status, 502);
  assert.deepEqual(JSON.parse(textPx), { error: "upstream request failed" });
  assertNoCredentialLeak(textPx, [PXMART_TOKEN]);
});

// ------------------------------------------------------------------- routes

test("empty upstream body is retried once and then succeeds", async (t) => {
  let calls = 0;
  const mock = installMockFetch({
    pxmart: () => {
      calls += 1;
      if (calls === 1) {
        return new Response("", {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return jsonResponse({ code: 0, result: { store: [{ storeName: "全聯測試" }] } });
    },
  });
  t.after(() => mock.restore());
  const res = await worker.fetch(proxyRequest("/proxy/pxmart/store"), makeEnv());
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), {
    code: 0,
    result: { store: [{ storeName: "全聯測試" }] },
  });
  assert.equal(calls, 2);
});

test("HTML login-page response becomes a clear 502, not passthrough", async (t) => {
  const mock = installMockFetch({
    pxmart: () =>
      new Response("<!DOCTYPE html><html><head><title>登入全聯福利中心</title></head></html>", {
        status: 200,
        headers: { "Content-Type": "text/html" },
      }),
  });
  t.after(() => mock.restore());
  const res = await worker.fetch(proxyRequest("/proxy/pxmart/store"), makeEnv());
  assert.equal(res.status, 502);
  assert.deepEqual(await res.json(), { error: "upstream_non_json" });
});

test("unknown routes return 404 (including 711 routes this worker does not own)", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  for (const path of ["/", "/proxy", "/proxy/pxmart", "/proxy/711/GetNearbyStoreList", "/token", "/favicon.ico"]) {
    const res = await worker.fetch(proxyRequest(path, { method: "POST", body: {} }), makeEnv());
    assert.equal(res.status, 404, path);
  }
  assert.equal(mock.calls.length, 0);
});
