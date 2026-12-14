# duskdeal data proxy worker (self-hosting guide)

This Cloudflare Worker holds the upstream credentials server-side and
forwards whitelisted business-data requests, returning the upstream
JSON unchanged. It replaces the former token broker: **`POST /token`
is retired (404)** — no access token ever leaves the worker. The 711
token exchange/refresh logic survives only to mint and cache the
worker's own LoveFood access token for injection into proxied calls.

```text
duskdeal-cli ──GET  /proxy/pxmart/store──────────────▶ this Worker ──▶ alb.pxpay.com.tw (PxPay token header)
             ──POST /proxy/711/<endpoint>────────────▶                ──▶ lovefood.openpoint.com.tw (worker token injected)
             ◀──────────────── upstream JSON, unchanged ──────────────┘
```

> **Breaking change:** worker and CLI must be upgraded together. Old
> CLIs that called `POST /token` get `404` and (without local 7-ELEVEN
> credentials) can no longer query 711. Release notes must say so.

## Endpoints

| Route | Method | Auth | Description |
|---|---|---|---|
| `/health` | GET | none | `{ok: true}` |
| `/proxy/pxmart/store` | GET | proxy key | Calls `https://alb.pxpay.com.tw/px-foodmap/app/store` with the server-side `PXMART_TOKEN` (`token` header, `User-Agent: PxPay/8.1.5`); returns the upstream status and body unchanged. The whole nationwide store list — no filtering. |
| `/proxy/711/GetNearbyStoreList` | POST | proxy key | Forwards the JSON body to the same LoveFood endpoint with the worker's token injected; returns upstream JSON unchanged. |
| `/proxy/711/GetStoreDetail` | POST | proxy key | As above. |
| `/proxy/711/GetStoreByAddress` | POST | proxy key | As above; the only caller query parameter forwarded is `keyword` (plus the worker's own `token`). |
| `/proxy/711/<anything else>` | POST | proxy key | `404` — the 711 surface is exactly those three endpoints. |
| `/token` | any | — | `404` (retired; no token is ever returned). |

Security properties, enforced by the worker itself:

- **Caller key:** when the `PROXY_KEY` secret is set, every `/proxy/*`
  route requires a matching `X-Duskdeal-Proxy-Key` header (mismatch or
  missing → `401 {error}`); `/health` never requires it. When
  `PROXY_KEY` is unset the proxy routes are open — **local development
  only, never deploy that way**. One shared key for all chains.
- **No client tokens:** 711 requests are rebuilt server-side — the
  caller's query string, `Authorization` header and any `token` body
  field are discarded; only the JSON body (minus `token`) and, for
  `GetStoreByAddress`, the `keyword` parameter are forwarded, with the
  worker-minted token added as the `token` query parameter and
  `Authorization: Bearer …` header.
- **Rate limiting:** every proxy route passes through the
  `TOKEN_LIMITER` ratelimits binding (`429` when exceeded). The
  binding is enforced at runtime: if it is not configured, proxy
  routes fail closed with `503 {error:"rate_limiter_not_configured"}`
  (only the explicit local-dev opt-in `ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1`
  enables the per-isolate fallback — see "Rate limiting" below).
- **No credential logging:** the worker logs nothing; keep it that way
  (in particular, never log request URLs or headers — the injected 711
  token travels in the upstream query string).

## Secrets

| Secret | Purpose |
|---|---|
| `MALL_KEY` | LoveFood mall AES key (app-wide constant, per OPENPOINT version) |
| `MID` / `GID` | The worker's own OPENPOINT member identifiers; used to mint/cache the worker's 711 access token |
| `PXMART_TOKEN` | Long-lived PX Pay app token for the PX Mart store route (no expiry; treat like a password) |
| `PROXY_KEY` | Shared caller key; clients send it as `X-Duskdeal-Proxy-Key` (CLI env `DUSKDEAL_PROXY_KEY`) |

`PROXY_KEY` generation: `openssl rand -hex 32`. Every authorized CLI
gets the same value via `DUSKDEAL_PROXY_KEY`. Setting it is mandatory
in production; unset means "open proxy" (dev only).

### `MALL_KEY` — app-wide constant (maintainer refreshes per app version)

An AES key string embedded in the OPENPOINT Android app
(`tw.net.pic.m.openpoint`, in the native `StringAdapter` table inside
`libapp-core-utils.so`, ordinal 15). Every install of the same app
version shares it; the CLI bundles it as `_DEFAULT_MALL_KEY` and this
worker uses the same value as a secret.

Refresh procedure (maintainer, once per app update):

```bash
# 1. Pull the (split) APKs you already have installed on your phone:
adb shell pm path tw.net.pic.m.openpoint
adb pull <each listed path> test/

# 2. Capture one sample mid_v for verification (Reqable/mitm with a
#    system-trusted CA, open the app's i珍食地圖, export the HAR).

# 3. Extract + verify + patch the bundled constants (the script
#    emulates the .so constructor with Unicorn; install its deps):
.venv/bin/pip install unicorn pyelftools
.venv/bin/python scripts/extract_mall_key.py \
    --split-apk test/split_config.arm64_v8a.apk \
    --har <capture.har>
```

The script emulates the native static constructor, XOR-decodes
StringAdapter entries (ordinal 15 = mall key, ordinal 4 = local-SP key
used to decode the app's stored MID/GID), verifies the mall key by
decrypting the captured `mid_v`, and patches both bundled constants in
`adapters/seven_eleven_tw/auth.py`. It prints only lengths/SUCCESS —
never the values. If it reports `FAIL`, the app changed its crypto;
re-derive from a fresh decompile of `oa.pb` before patching.

> The CLI already bundles the key for OPENPOINT 5.76.0. You only need
> this extraction when OPENPOINT ships a new native library and token
> generation starts failing with decryption/expired errors.

### `MID` / `GID` — the worker account's own member identifiers

Unlike the mall key, these are **per-account**: the worker acts as its
own OPENPOINT member toward LoveFood, minting its own short-lived
(~10 minute) access tokens server-side. Use a dedicated account if you
care about separation; anyone who can call your proxy with a valid
`PROXY_KEY` can query data as that member, so protect the key and be
aware the upstream may rate-limit/ban an abused pair — rotating to
another account's pair is just a secret update.

Obtain your own pair once, locally, via any of the CLI's import paths
(no value should ever be pasted into chat, issues, or git):

```bash
# Rooted device, no capture (recommended):
duskdeal setup import --from-device        # adb + su -> SharedPreferences
duskdeal setup import --prefs <prefs dir>  # same, from pulled XML files

# Captured traffic (rooted device with system CA):
duskdeal setup import --har <capture.har>  # decrypts captured mid_v

# Runtime dump (rooted device):
frida -U -f tw.net.pic.m.openpoint -l scripts/frida_dump_mid_gid.js
duskdeal setup import --mid '<MID>' --gid '<GID>'
```

This writes your local `mall.env` containing all three values — the
source for the secrets above. (`setup login` alone is **not**
sufficient: web account pages expose GID but never MID.)

### `PXMART_TOKEN` — PX Pay app token (long-lived)

The PX Mart store endpoint requires the PX Pay *app* token (the
`token` header issued to the native app). Obtain the worker account's
own token the same way CLI users do — interactively via
`python -m adapters.pxmart_tw.auth login`, or copied from your own PX
Pay app traffic (`DUSKDEAL_PXMART_TOKEN` in your local env/`pxmart.env`
is exactly this value). Web-login tokens (`loginJWTtoken`) are **not**
accepted by this endpoint. The token has no `exp` and is not revoked
by logout, so treat it as a long-lived password: it lives only in the
worker secret, and the worker returns only store JSON — never the
token (or anything derived from it) to callers.

## Deploy

Prerequisites: a Cloudflare account, Node.js 20+, and Wrangler
(`npx wrangler@4 …` works without a global install).

**Deployment checklist — do not deploy unless every item holds:**

1. All five secrets are set (below), including `PROXY_KEY`.
2. The `TOKEN_LIMITER` `[[ratelimits]]` binding is present in
   `wrangler.toml` and provisioned on the account (see "Rate limiting"
   below — if the account's plan cannot provision it, stop here).
3. `workers_dev = false` is set **and** a custom domain is attached to
   the worker (Dashboard → Workers & Pages → this worker → Settings →
   Domains & Routes). Without a custom domain the worker has no
   public URL; the default `*.workers.dev` host must not be used.

```bash
cd worker

# Secrets — values are read from your local credential files; type/paste
# them only into Wrangler's own prompt on your machine, never into chat:
npx wrangler secret put MALL_KEY
npx wrangler secret put MID
npx wrangler secret put GID
npx wrangler secret put PXMART_TOKEN
npx wrangler secret put PROXY_KEY   # openssl rand -hex 32

npx wrangler deploy
```

### Verify after deploying

Print only keys/status — never response bodies that could contain
anything credential-adjacent, and never the secrets themselves:

```bash
BASE=https://<your-custom-domain>

curl -s $BASE/health                                   # {"ok":true}
curl -s -o /dev/null -w '%{http_code}\n' -X POST $BASE/token -d '{}'   # 404 (retired)
curl -s -o /dev/null -w '%{http_code}\n' $BASE/proxy/pxmart/store      # 401 (no key)

# PX Mart (expect code 0 and a store list):
curl -s $BASE/proxy/pxmart/store -H "X-Duskdeal-Proxy-Key: $DUSKDEAL_PROXY_KEY" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(sorted(d), len(d['result']['store']))"

# 7-ELEVEN nearby (expect isSuccess true):
curl -s -X POST $BASE/proxy/711/GetNearbyStoreList \
  -H "X-Duskdeal-Proxy-Key: $DUSKDEAL_PROXY_KEY" -H 'Content-Type: application/json' \
  -d '{"CurrentLocation":{"Latitude":25.033,"Longitude":121.565},"SearchLocation":{"Latitude":25.033,"Longitude":121.565}}' \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(sorted(d), d.get('isSuccess'))"
```

Then point the CLI at this worker (self-hosting needs no code change;
there is no bundled per-chain proxy default — set the env vars to
your deployed worker origin):

```bash
export DUSKDEAL_711_PROXY_URL=https://<your-custom-domain>
export DUSKDEAL_PXMART_PROXY_URL=https://<your-custom-domain>
export DUSKDEAL_PROXY_KEY=<the PROXY_KEY value>
duskdeal nearby --lat <lat> --lng <lng> --chain seven-eleven-tw
```

End users with local credentials (`setup import`/`login`, env, or
`mall.env`) keep using login mode regardless of the proxy.

## Rate limiting

Configured as a **Workers `ratelimits` binding** in `wrangler.toml`
(not a dashboard WAF rule — `workers.dev` has no zone you own):

```toml
[[ratelimits]]
name = "TOKEN_LIMITER"
namespace_id = "1001"   # unique per account; don't reuse across workers

[ratelimits.simple]
limit = 60
period = 60             # only 10 or 60 allowed
```

The worker calls `env.TOKEN_LIMITER.limit({ key: ip })` on every proxy
route before doing any upstream work and returns `429` when exceeded.
Counting is per Cloudflare location and approximate — a best-effort
guard, not a hard cap. **The binding is required, and enforced at
runtime:** if `TOKEN_LIMITER` is not configured, proxy routes fail
closed with `503 {error:"rate_limiter_not_configured"}` and never
touch an upstream (`/health` is unaffected), so a mis-deployment
cannot silently degrade to weaker limiting. The only escape hatch is
the explicit local-development opt-in env var
`ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1` (or `=true`), which enables the
per-isolate in-memory fallback limiter for `wrangler dev` — **never
set it in production**. If the binding is missing from
`wrangler.toml` or failed to provision, do not deploy (a paid plan
may be needed for the binding).
Adjust `limit`/`period` and redeploy to taste. For a hard edge limit,
attach the custom domain and add a zone-level rule (Dashboard → your
zone → Security → WAF → Rate limiting rules: path contains `/proxy/`,
client-IP based, e.g. 60/60s → Block).

> If the account/plan cannot provision the ratelimits binding, stop —
> do not deploy without it.

## Tests

```bash
node --test worker/test/proxy.test.mjs
```

`worker/test/proxy.test.mjs` (node:test, mocked `fetch`) covers the
endpoint whitelist, proxy-key allow/deny, the rate-limit binding
(present → `429`, missing → fail-closed `503`, local-dev opt-in),
client-token stripping and worker-token injection for 711, the PX
Mart server-token header, `/token` retirement, upstream status/body
passthrough, and the no-credential-leak invariant on token-mint and
upstream fetch failures (generic `502`, no token/`mid_v`/URL).

## Operations

- **Rotate mall secrets** (new key after an app update, or a new
  MID/GID pair): re-extract as above, `npx wrangler secret put <NAME>`
  here, then release a CLI with the refreshed `_DEFAULT_MALL_KEY`
  (MID/GID in users' local `mall.env` keep working when only the key
  rotates — key and pair must simply match upstream's current
  expectations; if exchange starts failing, update both).
- **Rotate `PXMART_TOKEN`:** log in again as the worker account
  (`python -m adapters.pxmart_tw.auth login`, or capture a fresh app
  token), `npx wrangler secret put PXMART_TOKEN`, and re-run the PX
  Mart verification curl above. Callers are unaffected (the token
  never reaches them). Rotate immediately if the value was ever pasted
  anywhere — it does not expire on its own.
- **Rotate `PROXY_KEY`:** generate a new value (`openssl rand -hex 32`),
  `npx wrangler secret put PROXY_KEY`, and update `DUSKDEAL_PROXY_KEY`
  for **every** authorized CLI in the same step. The old key stops
  working the moment the secret changes; stale CLIs get `401` (with an
  error naming `DUSKDEAL_PROXY_KEY`) until updated — there is no grace
  period, so coordinate the rollout.
- **Cloudflare API tokens** used for deployment are management-only:
  rotate/delete them after deploying. The worker runs on its own
  secrets and needs no API token at runtime.
- **Abuse response:** tighten the binding limit, add a custom-domain
  WAF rule, rotate `PROXY_KEY`, and/or rotate the MID/GID pair or
  `PXMART_TOKEN`. Worker-minted 711 access tokens expire in ~10
  minutes and never leave the worker, which bounds the value of
  anything a caller harvests.
- **Local dev:** `npx wrangler dev` with a local `.dev.vars` file
  (`MALL_KEY=…` etc., gitignored) — never commit real secrets. Without
  a ratelimits binding locally, set `ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1`
  in `.dev.vars` to opt into the per-isolate fallback limiter (without
  it proxy routes return `503 rate_limiter_not_configured`); that
  opt-in — like an unset `PROXY_KEY` — must never reach production.
