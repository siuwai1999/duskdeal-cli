// duskdeal-cli token broker.
//
// Holds the mall credentials (MALL_KEY / MID / GID) server-side and
// hands out short-lived LoveFood AccessTokens to the CLI:
//
//   POST /token -> { "access_token": "...", "expires_at": <epoch s>, "token_type": "Bearer" }
//   GET  /health -> { "ok": true }
//
// The RefreshToken never leaves this worker. Access tokens minted by
// the exchange live ~10 minutes; this worker caches one and renews it
// via the refresh grant, falling back to a fresh exchange (newly
// generated mid_v) when refresh fails.
//
// Abuse note: there is deliberately no browser captcha here (the CLI
// cannot solve one). Protect the deployment with a Cloudflare
// rate-limiting rule on POST /token (e.g. 60 req/min/IP) in the
// dashboard; the in-isolate limiter below is only a first line.

const UPSTREAM_ORIGIN = "https://lovefood.openpoint.com.tw";
const EXCHANGE_PATH = "/LoveFood/api/v1/auth/exchange";
const REFRESH_PATH = "/LoveFood/api/v1/auth/refresh";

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

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/health") {
      return Response.json({ ok: true });
    }
    if (url.pathname !== "/token") {
      return Response.json({ error: "not_found" }, { status: 404 });
    }
    if (request.method !== "POST") {
      return Response.json({ error: "method_not_allowed" }, { status: 405 });
    }
    if (!env.MALL_KEY || !env.MID || !env.GID) {
      return Response.json({ error: "broker not configured" }, { status: 500 });
    }

    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    // Native rate-limiting binding (see wrangler.toml); falls back to
    // the in-isolate limiter above when the binding is unavailable
    // (e.g. local `wrangler dev` without the binding configured).
    if (env.TOKEN_LIMITER) {
      const { success } = await env.TOKEN_LIMITER.limit({ key: ip });
      if (!success) {
        return Response.json({ error: "rate_limited" }, { status: 429 });
      }
    } else if (rateLimited(ip)) {
      return Response.json({ error: "rate_limited" }, { status: 429 });
    }

    try {
      const accessToken = await getToken(env);
      return Response.json({
        access_token: accessToken,
        expires_at: Math.floor(expiresAtMs / 1000),
        token_type: "Bearer",
      });
    } catch (err) {
      return Response.json(
        { error: String(err?.message || err) },
        { status: 502 },
      );
    }
  },
};
