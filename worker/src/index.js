// duskdeal-cli data proxy worker.
//
// Holds the upstream credentials server-side and forwards whitelisted
// business-data requests, returning the upstream JSON unchanged:
//
//   GET  /health                    -> { "ok": true } (no proxy key needed)
//   GET  /proxy/pxmart/store        -> PX Mart store list (server-side PX Pay token)
//   POST /proxy/711/<endpoint>      -> LoveFood data for the three whitelisted
//                                      endpoints, with a worker-minted token injected
//
// The former POST /token broker route is retired (404): no access token
// ever leaves this worker. The 711 exchange/refresh logic below is kept
// solely to mint and cache the worker's own LoveFood access token.
//
// Caller auth: when the PROXY_KEY secret is set, every /proxy/* route
// requires a matching `X-Duskdeal-Proxy-Key` header (401 otherwise);
// when it is unset the routes are open (local development only). The
// TOKEN_LIMITER rate-limit binding is REQUIRED at runtime: proxy routes
// fail closed with 503 when it is not configured, so a mis-deployment
// cannot silently degrade to the weak per-isolate limiter. The sole
// exception is the explicit local-dev opt-in
// `ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1` (or `=true`), which enables the
// in-isolate fallback for `wrangler dev` only — never set it in
// production. /health is unaffected either way. Nothing here logs
// tokens or `mid_v` values — in fact nothing is logged at all.

const UPSTREAM_ORIGIN = "https://lovefood.openpoint.com.tw";
const EXCHANGE_PATH = "/LoveFood/api/v1/auth/exchange";
const REFRESH_PATH = "/LoveFood/api/v1/auth/refresh";
const LOVEFOOD_API_BASE = `${UPSTREAM_ORIGIN}/LoveFood/api`;
const PXMART_STORE_URL = "https://alb.pxpay.com.tw/px-foodmap/app/store";
const PXMART_USER_AGENT = "PxPay/8.1.5";

const ALLOWED_711_ENDPOINTS = new Set([
  "GetNearbyStoreList",
  "GetStoreDetail",
  "GetStoreByAddress",
]);

const PROXY_KEY_HEADER = "X-Duskdeal-Proxy-Key";

const TOKEN_REQUEST_HEADERS = {
  "User-Agent":
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1",
  Accept: "application/json",
  "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
  "Content-Type": "application/json",
};

const TIME_FORMATTER = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Taipei",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

let cachedAccessToken = null;
let cachedRefreshToken = null;
let expiresAtMs = 0;
let inflight = null;

// Best-effort per-isolate rate limiter (60 requests / minute / IP).
// Used ONLY under the explicit local-dev opt-in
// ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1|true when the TOKEN_LIMITER binding
// is absent; otherwise a missing binding fails closed (503, see below).
const rateWindows = new Map();
function rateLimited(ip) {
  const now = Date.now();
  const windowStart = Math.floor(now / 60000) * 60000;
  let entry = rateWindows.get(ip);
  if (!entry || entry.start !== windowStart) {
    entry = { start: windowStart, count: 0 };
    rateWindows.set(ip, entry);
  }
  entry.count += 1;
  if (rateWindows.size > 10000) rateWindows.clear();
  return entry.count > 60;
}

function taipeiTimestamp() {
  const parts = Object.fromEntries(
    TIME_FORMATTER.formatToParts(new Date())
      .filter(({ type }) => type !== "literal")
      .map(({ type, value }) => [type, value]),
  );
  return `${parts.year}/${parts.month}/${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
}

function base64Url(bytes) {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function generateMidV(env) {
  const encoder = new TextEncoder();
  const keyBytes = encoder.encode(env.MALL_KEY);
  const aesKey = new Uint8Array(32);
  aesKey.set(keyBytes.slice(0, 32));
  const iv = new Uint8Array(12);
  iv.set(keyBytes.slice(0, 12));

  // Field order matters (matches the app's Gson payload).
  const payload = {
    MID_V: "",
    TimeStamp: taipeiTimestamp(),
    MID: env.MID,
    GID: env.GID,
    VCode: "",
  };
  const key = await crypto.subtle.importKey(
    "raw",
    aesKey,
    "AES-GCM",
    false,
    ["encrypt"],
  );
  const encrypted = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv, tagLength: 128 },
    key,
    encoder.encode(JSON.stringify(payload)),
  );
  return base64Url(new Uint8Array(encrypted));
}

function expiryFromJwt(token) {
  try {
    const payload = token.split(".")[1];
    const claims = JSON.parse(
      atob(payload.replace(/-/g, "+").replace(/_/g, "/")),
    );
    if (typeof claims.exp === "number") return claims.exp * 1000 - 60000;
  } catch {
    // fall through to the default below
  }
  return Date.now() + 9 * 60 * 1000; // upstream tokens live ~10 minutes
}

async function postToken(path, body) {
  const response = await fetch(`${UPSTREAM_ORIGIN}${path}`, {
    method: "POST",
    headers: TOKEN_REQUEST_HEADERS,
    body: JSON.stringify(body),
  });
  let payload = null;
  try {
    payload = await response.json();
  } catch {
    // handled below
  }
  if (!response.ok || !payload || payload.isSuccess === false || !payload.element?.AccessToken) {
    const detail = payload?.message || `HTTP ${response.status}`;
    throw new Error(`LoveFood token request failed: ${detail}`);
  }
  cachedAccessToken = payload.element.AccessToken;
  if (payload.element.RefreshToken) {
    cachedRefreshToken = payload.element.RefreshToken;
  }
  expiresAtMs = expiryFromJwt(cachedAccessToken);
  return cachedAccessToken;
}

async function exchange(env) {
  const midV = await generateMidV(env);
  return postToken(EXCHANGE_PATH, { UniopenMemberToken: midV });
}

async function refresh(env) {
  if (!cachedRefreshToken) throw new Error("no cached refresh token");
  return postToken(REFRESH_PATH, { RefreshToken: cachedRefreshToken });
}

async function getToken(env) {
  if (cachedAccessToken && Date.now() < expiresAtMs) return cachedAccessToken;
  if (inflight) return inflight;
  inflight = (async () => {
    try {
      if (cachedRefreshToken) return await refresh(env);
    } catch {
      cachedRefreshToken = null;
      cachedAccessToken = null;
    }
    return exchange(env);
  })().finally(() => {
    inflight = null;
  });
  return inflight;
}

// --------------------------------------------------------------- proxy auth

export function isAllowed711Endpoint(name) {
  return ALLOWED_711_ENDPOINTS.has(name);
}

function timingSafeEqual(a, b) {
  const encoder = new TextEncoder();
  const bytesA = encoder.encode(a);
  const bytesB = encoder.encode(b);
  let diff = bytesA.length ^ bytesB.length;
  const len = Math.max(bytesA.length, bytesB.length);
  for (let i = 0; i < len; i += 1) {
    diff |= (bytesA[i] ?? 0) ^ (bytesB[i] ?? 0);
  }
  return diff === 0;
}

export function checkProxyKey(request, env) {
  if (!env?.PROXY_KEY) return true;
  const provided = request?.headers?.get?.(PROXY_KEY_HEADER);
  if (!provided) return false;
  return timingSafeEqual(provided, env.PROXY_KEY);
}

const ALLOW_LOCAL_RATE_LIMIT_FALLBACK_ENV = "ALLOW_LOCAL_RATE_LIMIT_FALLBACK";

function localRateLimitFallbackAllowed(env) {
  const value = env?.[ALLOW_LOCAL_RATE_LIMIT_FALLBACK_ENV];
  return value === "1" || (typeof value === "string" && value.toLowerCase() === "true");
}

// Returns a Response when the request must not proceed (429 rate limited
// or 503 rate limiter not configured), or null when it may proceed.
// A missing TOKEN_LIMITER binding fails closed (503) unless the
// explicit local-dev opt-in ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1|true is
// set, in which case the per-isolate fallback limiter applies.
async function rateLimitResponse(request, env) {
  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  if (env.TOKEN_LIMITER) {
    const { success } = await env.TOKEN_LIMITER.limit({ key: ip });
    return success
      ? null
      : Response.json({ error: "rate_limited" }, { status: 429 });
  }
  if (!localRateLimitFallbackAllowed(env)) {
    return Response.json(
      { error: "rate_limiter_not_configured" },
      { status: 503 },
    );
  }
  return rateLimited(ip)
    ? Response.json({ error: "rate_limited" }, { status: 429 })
    : null;
}

// Return the upstream status/body (and content type) unchanged, without
// echoing anything credential-bearing into logs or error bodies.
async function passthrough(upstream) {
  const text = await upstream.text();
  const headers = {};
  const contentType = upstream.headers?.get?.("Content-Type");
  if (contentType) headers["Content-Type"] = contentType;
  return new Response(text, { status: upstream.status, headers });
}

function upstreamFailed() {
  // Deliberately generic: transport/token errors must not carry URLs or
  // messages that could embed a token value.
  return Response.json({ error: "upstream request failed" }, { status: 502 });
}

// ------------------------------------------------------------------- routes

async function handlePxmart(request, env) {
  if (request.method !== "GET") {
    return Response.json({ error: "method_not_allowed" }, { status: 405 });
  }
  if (!env.PXMART_TOKEN) {
    return Response.json({ error: "proxy not configured" }, { status: 500 });
  }
  let upstream;
  try {
    upstream = await fetch(PXMART_STORE_URL, {
      method: "GET",
      headers: {
        token: env.PXMART_TOKEN,
        "User-Agent": PXMART_USER_AGENT,
        Accept: "application/json",
      },
    });
  } catch {
    return upstreamFailed();
  }
  return passthrough(upstream);
}

async function handle711(request, env, rawEndpoint, url) {
  if (request.method !== "POST") {
    return Response.json({ error: "method_not_allowed" }, { status: 405 });
  }
  let endpoint;
  try {
    endpoint = decodeURIComponent(rawEndpoint);
  } catch {
    return Response.json({ error: "not_found" }, { status: 404 });
  }
  if (!isAllowed711Endpoint(endpoint)) {
    return Response.json({ error: "not_found" }, { status: 404 });
  }
  if (!env.MALL_KEY || !env.MID || !env.GID) {
    return Response.json({ error: "proxy not configured" }, { status: 500 });
  }

  // Forward the caller's JSON body, minus any client-supplied token field.
  let body = {};
  const text = await request.text();
  if (text.trim() !== "") {
    try {
      body = JSON.parse(text);
    } catch {
      return Response.json({ error: "invalid_json" }, { status: 400 });
    }
    if (body !== null && typeof body === "object" && !Array.isArray(body)) {
      delete body.token;
    }
  }

  let accessToken;
  try {
    accessToken = await getToken(env);
  } catch {
    return upstreamFailed();
  }

  // Build the upstream query from scratch: only the worker's own token,
  // plus `keyword` for GetStoreByAddress. No other client parameter (and
  // never a client token) is forwarded.
  const upstreamUrl = new URL(`${LOVEFOOD_API_BASE}/${endpoint}`);
  upstreamUrl.searchParams.set("token", accessToken);
  if (endpoint === "GetStoreByAddress") {
    const keyword = url.searchParams.get("keyword");
    if (keyword !== null) upstreamUrl.searchParams.set("keyword", keyword);
  }

  let upstream;
  try {
    upstream = await fetch(upstreamUrl, {
      method: "POST",
      headers: {
        ...TOKEN_REQUEST_HEADERS,
        Authorization: `Bearer ${accessToken}`,
      },
      body: JSON.stringify(body),
    });
  } catch {
    return upstreamFailed();
  }
  return passthrough(upstream);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const { pathname } = url;

    if (pathname === "/health") {
      if (request.method !== "GET") {
        return Response.json({ error: "method_not_allowed" }, { status: 405 });
      }
      return Response.json({ ok: true });
    }

    const isPxmart = pathname === "/proxy/pxmart/store";
    const match711 = pathname.match(/^\/proxy\/711\/([^/]+)$/);
    if (!isPxmart && !match711) {
      return Response.json({ error: "not_found" }, { status: 404 });
    }

    // All proxy routes: shared caller key (when configured), then the
    // rate-limit binding (fail closed with 503 when unconfigured and
    // the local-dev fallback opt-in is not set).
    if (!checkProxyKey(request, env)) {
      return Response.json({ error: "invalid_proxy_key" }, { status: 401 });
    }
    const limited = await rateLimitResponse(request, env);
    if (limited) return limited;

    if (isPxmart) return handlePxmart(request, env);
    return handle711(request, env, match711[1], url);
  },
};
