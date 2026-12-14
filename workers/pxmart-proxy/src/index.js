// duskdeal-cli PX Mart data proxy worker (duskdeal-pxmart-proxy).
//
// Holds the PX Pay credential server-side and forwards the store-list
// request, returning the upstream JSON unchanged:
//
//   GET  /health                    -> { "ok": true } (no proxy key needed)
//   GET  /proxy/pxmart/store        -> PX Mart store list (server-side PX Pay token)
//
// This worker owns ONLY the PX Mart store route (the 711 routes live in
// the separate duskdeal-711-proxy worker). No token ever leaves this
// worker: the caller sends no upstream credential, and the server-side
// PXMART_TOKEN is injected as the `token` header on the upstream call.
//
// Caller auth: when the PROXY_KEY secret is set, the proxy route
// requires a matching `X-Duskdeal-Proxy-Key` header (401 otherwise);
// when it is unset the route is open (local development only). The
// TOKEN_LIMITER rate-limit binding is REQUIRED at runtime: the proxy
// route fails closed with 503 when it is not configured, so a
// mis-deployment cannot silently degrade to the weak per-isolate
// limiter. The sole exception is the explicit local-dev opt-in
// `ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1` (or `=true`), which enables the
// in-isolate fallback for `wrangler dev` only — never set it in
// production. /health is unaffected either way. Nothing here logs
// tokens — in fact nothing is logged at all.

const PXMART_STORE_URL = "https://alb.pxpay.com.tw/px-foodmap/app/store";
const PXMART_USER_AGENT = "PxPay/8.1.5";

const PROXY_KEY_HEADER = "X-Duskdeal-Proxy-Key";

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

// --------------------------------------------------------------- proxy auth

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
function passthroughWithBody(upstream, text) {
  const headers = {};
  const contentType = upstream.headers?.get?.("Content-Type");
  if (contentType) headers["Content-Type"] = contentType;
  return new Response(text, { status: upstream.status, headers });
}

function upstreamFailed() {
  // Deliberately generic: transport errors must not carry URLs or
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
  let text = "";
  // The upstream intermittently returns an empty body with 200; retry
  // once before passing that empty body through (the CLI would fail
  // JSON parsing on it as a hard error).
  for (let attempt = 0; attempt < 2; attempt += 1) {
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
    text = await upstream.text();
    if (text.trim() !== "") break;
  }
  // The upstream answers requests from non-Taiwan egress locations with
  // an HTML login page (HTTP 200) instead of JSON. Placement pins this
  // worker near Taiwan (see wrangler.toml), but if a request still lands
  // elsewhere, surface a clear error code instead of passing HTML
  // through to the CLI's JSON parser.
  if (text.trim().startsWith("<")) {
    return Response.json({ error: "upstream_non_json" }, { status: 502 });
  }
  return passthroughWithBody(upstream, text);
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
    if (!isPxmart) {
      return Response.json({ error: "not_found" }, { status: 404 });
    }

    // The proxy route: shared caller key (when configured), then the
    // rate-limit binding (fail closed with 503 when unconfigured and
    // the local-dev fallback opt-in is not set).
    if (!checkProxyKey(request, env)) {
      return Response.json({ error: "invalid_proxy_key" }, { status: 401 });
    }
    const limited = await rateLimitResponse(request, env);
    if (limited) return limited;

    return handlePxmart(request, env);
  },
};
