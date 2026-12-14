// Tests for the whitelisted data-proxy worker (node:test, mocked fetch).
//
// Run: node --test worker/test/proxy.test.mjs
//
// Global fetch is replaced per test; the worker's module-level 711 token
// cache intentionally persists across tests in this process (the token
// value minted by the fake exchange below stays constant).

import assert from "node:assert/strict";
import { test } from "node:test";

import workerDefault, * as workerModule from "../src/index.js";

const worker = workerDefault.default ?? workerDefault;
const { isAllowed711Endpoint, checkProxyKey } = workerModule;

const WORKER_TOKEN = "worker-minted-711-token-value";
const CLIENT_TOKEN = "client-supplied-token-value";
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

// Fake upstream router. `overrides` may supply per-route handlers
// (exchange / refresh / pxmart / lovefood) returning a Response.
function installMockFetch(overrides = {}) {
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const target = String(url);
    calls.push({ url: target, init });
    if (target.includes("/v1/auth/exchange")) {
      if (overrides.exchange) return overrides.exchange(url, init);
      return jsonResponse({
        isSuccess: true,
        element: { AccessToken: WORKER_TOKEN, RefreshToken: "worker-refresh-value" },
      });
    }
    if (target.includes("/v1/auth/refresh")) {
      if (overrides.refresh) return overrides.refresh(url, init);
      return jsonResponse({
        isSuccess: true,
        element: { AccessToken: WORKER_TOKEN, RefreshToken: "worker-refresh-value" },
      });
    }
    if (target.includes("alb.pxpay.com.tw")) {
      if (overrides.pxmart) return overrides.pxmart(url, init);
      return jsonResponse({ code: 0, result: { store: [{ storeName: "全聯測試" }] } });
    }
    if (target.includes("lovefood.openpoint.com.tw")) {
      if (overrides.lovefood) return overrides.lovefood(url, init);
      return jsonResponse({ isSuccess: true, element: { StoreStockItemList: [] } });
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
    MALL_KEY: "0123456789abcdef0123456789abcdef",
    MID: "test-mid",
    GID: "test-gid",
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

function business711Calls(calls) {
  return calls.filter(
    (c) => c.url.includes("lovefood.openpoint.com.tw") && !c.url.includes("/v1/auth/"),
  );
}

// ---------------------------------------------------------------- helpers

test("isAllowed711Endpoint whitelists exactly the three endpoints", () => {
  assert.equal(typeof isAllowed711Endpoint, "function");
  for (const ok of ["GetNearbyStoreList", "GetStoreDetail", "GetStoreByAddress"]) {
    assert.equal(isAllowed711Endpoint(ok), true, ok);
  }
  for (const bad of [
    "GetStoreList",
    "getnearbyStoreList",
    "GetNearbyStoreList ",
    "",
    "../GetNearbyStoreList",
    "GetNearbyStoreList/extra",
    undefined,
    null,
  ]) {
    assert.equal(isAllowed711Endpoint(bad), false, String(bad));
  }
});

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

// -------------------------------------------------------------------- /token

test("POST /token is retired (404, no token returned, no upstream call)", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  for (const method of ["POST", "GET"]) {
    const res = await worker.fetch(
      proxyRequest("/token", { method, body: method === "POST" ? {} : undefined }),
      makeEnv(),
    );
    assert.equal(res.status, 404, method);
    const body = await res.json();
    assert.equal("access_token" in body, false);
    assert.equal(JSON.stringify(body).includes(WORKER_TOKEN), false);
  }
  assert.equal(mock.calls.length, 0);
});

// ------------------------------------------------------------- proxy key 401

test("proxy routes reject a wrong/missing key with 401 when PROXY_KEY is set", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const env = makeEnv();

  const pxWrong = await worker.fetch(
    proxyRequest("/proxy/pxmart/store", { key: "nope" }),
    env,
  );
  assert.equal(pxWrong.status, 401);
  assert.ok((await pxWrong.json()).error);

  const pxMissing = await worker.fetch(
    proxyRequest("/proxy/pxmart/store", { key: null }),
    env,
  );
  assert.equal(pxMissing.status, 401);

  const e711Wrong = await worker.fetch(
    proxyRequest("/proxy/711/GetNearbyStoreList", {
      method: "POST",
      key: "nope",
      body: {},
    }),
    env,
  );
  assert.equal(e711Wrong.status, 401);

  // Nothing reached an upstream while unauthenticated.
  assert.equal(mock.calls.length, 0);

  // Correct key passes through to the upstream mock.
  const pxOk = await worker.fetch(proxyRequest("/proxy/pxmart/store"), env);
  assert.equal(pxOk.status, 200);
  assert.equal(mock.calls.length, 1);
});

test("proxy routes allow requests when PROXY_KEY is not configured (local dev)", async (t) => {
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

test("proxy routes honour the rate-limit binding (429, upstream untouched)", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const env = makeEnv({ TOKEN_LIMITER: { limit: async () => ({ success: false }) } });
  const res = await worker.fetch(proxyRequest("/proxy/pxmart/store"), env);
  assert.equal(res.status, 429);
  assert.equal(mock.calls.length, 0);
});

test("proxy routes fail closed (503) when the rate-limit binding is missing", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const env = makeEnv({ TOKEN_LIMITER: undefined });

  const px = await worker.fetch(proxyRequest("/proxy/pxmart/store"), env);
  assert.equal(px.status, 503);
  assert.deepEqual(await px.json(), { error: "rate_limiter_not_configured" });

  const e711 = await worker.fetch(
    proxyRequest("/proxy/711/GetNearbyStoreList", { method: "POST", body: {} }),
    env,
  );
  assert.equal(e711.status, 503);
  assert.deepEqual(await e711.json(), { error: "rate_limiter_not_configured" });

  // No upstream call (and no token minting) on either route.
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

  // Opt-in set: in-isolate fallback limiter applies and the request proceeds.
  const optIn = makeEnv({
    TOKEN_LIMITER: undefined,
    ALLOW_LOCAL_RATE_LIMIT_FALLBACK: "1",
  });
  const ok = await worker.fetch(proxyRequest("/proxy/pxmart/store"), optIn);
  assert.equal(ok.status, 200);
  assert.equal(mock.calls.length, 1);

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
  assert.equal(mock.calls.length, 1);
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

// ---------------------------------------------------------------------- 711

// NOTE: this test must run before any successful 711 call in this file —
// the worker's module-level token cache would otherwise hold a minted
// token and getToken() would never reach the failing exchange mock.
test("711 token-mint failure returns a generic 502 with no credential leak", async (t) => {
  const mock = installMockFetch({
    exchange: () => {
      throw new Error(`exchange failed for ${LEAK_URL} mid_v=${LEAK_MIDV} token=${LEAK_TOKEN}`);
    },
  });
  t.after(() => mock.restore());

  const res = await worker.fetch(
    proxyRequest("/proxy/711/GetNearbyStoreList", { method: "POST", body: {} }),
    makeEnv(),
  );
  const text = await res.text();
  assert.equal(res.status, 502);
  assert.deepEqual(JSON.parse(text), { error: "upstream request failed" });
  assertNoCredentialLeak(text, [WORKER_TOKEN]);
  // The exchange was attempted, but no business call was made.
  assert.equal(business711Calls(mock.calls).length, 0);
});

test("711 route rejects non-whitelisted endpoints with 404 (no upstream call)", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  for (const endpoint of ["DeleteStore", "v1/auth/exchange", "GetNearbyStoreList/extra"]) {
    const res = await worker.fetch(
      proxyRequest(`/proxy/711/${endpoint}`, { method: "POST", body: {} }),
      makeEnv(),
    );
    assert.equal(res.status, 404, endpoint);
  }
  assert.equal(mock.calls.length, 0);
});

test("711 route strips client token/params and injects the worker token", async (t) => {
  const upstreamPayload = { isSuccess: true, element: { StoreStockItemList: [{ StoreNo: "1" }] } };
  const mock = installMockFetch({ lovefood: () => jsonResponse(upstreamPayload) });
  t.after(() => mock.restore());

  const body = {
    CurrentLocation: { Latitude: 25.033, Longitude: 121.565 },
    SearchLocation: { Latitude: 25.033, Longitude: 121.565 },
    token: CLIENT_TOKEN,
  };
  const res = await worker.fetch(
    proxyRequest(
      `/proxy/711/GetNearbyStoreList?token=${CLIENT_TOKEN}&keyword=evil&other=evil`,
      {
        method: "POST",
        body,
        // A client Authorization header must never be forwarded either.
        ip: nextIp(),
      },
    ),
    makeEnv(),
  );
  const text = await res.text();
  assert.equal(res.status, 200);
  assert.deepEqual(JSON.parse(text), upstreamPayload);
  assert.equal(text.includes(WORKER_TOKEN), false);
  assert.equal(text.includes(CLIENT_TOKEN), false);

  const calls = business711Calls(mock.calls);
  assert.equal(calls.length, 1);
  const [call] = calls;
  const upstreamUrl = new URL(call.url);
  assert.equal(
    `${upstreamUrl.origin}${upstreamUrl.pathname}`,
    "https://lovefood.openpoint.com.tw/LoveFood/api/GetNearbyStoreList",
  );
  // Worker token injected server-side; client token/params gone.
  assert.equal(upstreamUrl.searchParams.get("token"), WORKER_TOKEN);
  assert.equal(upstreamUrl.searchParams.has("keyword"), false);
  assert.equal(upstreamUrl.searchParams.has("other"), false);
  assert.equal(call.init.headers.Authorization, `Bearer ${WORKER_TOKEN}`);
  const forwardedBody = JSON.parse(call.init.body);
  assert.deepEqual(forwardedBody.CurrentLocation, { Latitude: 25.033, Longitude: 121.565 });
  assert.equal("token" in forwardedBody, false);
  assert.equal(JSON.stringify(call).includes(CLIENT_TOKEN), false);
});

test("upstream fetch failure returns a generic 502 with no credential leak (711 + pxmart)", async (t) => {
  // Runs after a successful 711 mint above, so the business call itself
  // (with the cached worker token in its URL/headers) is what fails.
  const mock = installMockFetch({
    lovefood: () => {
      throw new Error(`fetch failed for ${LEAK_URL} mid_v=${LEAK_MIDV} token=${WORKER_TOKEN}`);
    },
    pxmart: () => {
      throw new Error(`fetch failed token=${PXMART_TOKEN} ${LEAK_URL}`);
    },
  });
  t.after(() => mock.restore());

  const res711 = await worker.fetch(
    proxyRequest("/proxy/711/GetNearbyStoreList", { method: "POST", body: {} }),
    makeEnv(),
  );
  const text711 = await res711.text();
  assert.equal(res711.status, 502);
  assert.deepEqual(JSON.parse(text711), { error: "upstream request failed" });
  assertNoCredentialLeak(text711, [WORKER_TOKEN]);

  const resPx = await worker.fetch(proxyRequest("/proxy/pxmart/store"), makeEnv());
  const textPx = await resPx.text();
  assert.equal(resPx.status, 502);
  assert.deepEqual(JSON.parse(textPx), { error: "upstream request failed" });
  assertNoCredentialLeak(textPx, [PXMART_TOKEN]);
});

test("711 GetStoreByAddress forwards only the keyword param (plus worker token)", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const keyword = "台北車站";
  const res = await worker.fetch(
    proxyRequest(
      `/proxy/711/GetStoreByAddress?keyword=${encodeURIComponent(keyword)}&token=${CLIENT_TOKEN}&debug=1`,
      { method: "POST", body: {} },
    ),
    makeEnv(),
  );
  assert.equal(res.status, 200);

  const calls = business711Calls(mock.calls);
  assert.equal(calls.length, 1);
  const upstreamUrl = new URL(calls[0].url);
  assert.equal(
    `${upstreamUrl.origin}${upstreamUrl.pathname}`,
    "https://lovefood.openpoint.com.tw/LoveFood/api/GetStoreByAddress",
  );
  assert.equal(upstreamUrl.searchParams.get("keyword"), keyword);
  assert.equal(upstreamUrl.searchParams.get("token"), WORKER_TOKEN);
  assert.equal(upstreamUrl.searchParams.has("debug"), false);
  assert.equal(JSON.stringify(calls[0]).includes(CLIENT_TOKEN), false);
  assert.deepEqual(JSON.parse(calls[0].init.body), {});
});

test("711 route passes through an upstream error status and body", async (t) => {
  const mock = installMockFetch({
    lovefood: () => jsonResponse({ isSuccess: false, message: "boom" }, 502),
  });
  t.after(() => mock.restore());
  const res = await worker.fetch(
    proxyRequest("/proxy/711/GetStoreDetail", {
      method: "POST",
      body: { StoreNo: "254878" },
    }),
    makeEnv(),
  );
  assert.equal(res.status, 502);
  assert.deepEqual(await res.json(), { isSuccess: false, message: "boom" });
});

test("711 route returns 500 without calling upstream when mall secrets are unset", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  const env = makeEnv({ MID: undefined });
  // Force the cached-token path to miss by using a fresh... the in-process
  // cache may already hold a token; the config check must run before any
  // business call regardless.
  const res = await worker.fetch(
    proxyRequest("/proxy/711/GetNearbyStoreList", { method: "POST", body: {} }),
    env,
  );
  assert.equal(res.status, 500);
  assert.equal(business711Calls(mock.calls).length, 0);
});

test("unknown routes return 404", async (t) => {
  const mock = installMockFetch();
  t.after(() => mock.restore());
  for (const path of ["/", "/proxy", "/proxy/pxmart", "/proxy/711", "/favicon.ico"]) {
    const res = await worker.fetch(proxyRequest(path, { method: "POST", body: {} }), makeEnv());
    assert.equal(res.status, 404, path);
  }
  assert.equal(mock.calls.length, 0);
});
