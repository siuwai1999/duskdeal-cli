# duskdeal-711-proxy (7-ELEVEN data proxy worker)

This Cloudflare Worker holds the LoveFood credentials server-side and
forwards whitelisted 7-ELEVEN business-data requests, returning the
upstream JSON unchanged. It replaces the former combined
`duskdeal-token-broker` worker's 711 surface: **`POST /token` stays
retired (404)** — no access token ever leaves this worker. The
exchange/refresh logic exists only to mint and cache this worker's own
LoveFood access token for injection into proxied calls.

The old `duskdeal-token-broker` worker is retired **after** this 711
worker has been deployed and verified live (removal is a separate
Cloudflare-side step, not part of this repo change). Deploy and verify
this worker first, point the CLI at it, then delete the old worker.

```text
duskdeal-cli ──POST /proxy/711/<endpoint>──▶ this Worker ──▶ lovefood.openpoint.com.tw (worker token injected)
             ◀──────────── upstream JSON, unchanged ────────┘
```

PX Mart has its own separate worker (`workers/pxmart-proxy/`, deployed
as `duskdeal-pxmart-proxy`); the two workers share only the caller key
value (`PROXY_KEY` / CLI env `DUSKDEAL_PROXY_KEY`).

## Routes

| Route | Method | Auth | Description |
|---|---|---|---|
| `/health` | GET | none | `{ok: true}` |
| `/proxy/711/GetNearbyStoreList` | POST | proxy key | Forwards the JSON body to the same LoveFood endpoint with the worker's token injected; returns upstream JSON unchanged. |
| `/proxy/711/GetStoreDetail` | POST | proxy key | As above. |
| `/proxy/711/GetStoreByAddress` | POST | proxy key | As above; the only caller query parameter forwarded is `keyword` (plus the worker's own `token`). |
| `/proxy/711/<anything else>` | POST | proxy key | `404` — the 711 surface is exactly those three endpoints. |
| `/token` | any | — | `404` (retired; no token is ever returned). |
| everything else (incl. `/proxy/pxmart/store`) | any | — | `404` — that route belongs to the pxmart worker. |

Security properties, enforced by the worker itself:

- **Caller key:** when the `PROXY_KEY` secret is set, every `/proxy/*`
  route requires a matching `X-Duskdeal-Proxy-Key` header (mismatch or
  missing → `401 invalid_proxy_key`); `/health` never requires it. When
  `PROXY_KEY` is unset the proxy routes are open — **local development
  only, never deploy that way**.
- **No client tokens:** requests are rebuilt server-side — the caller's
  query string, `Authorization` header and any `token` body field are
  discarded; only the JSON body (minus `token`) and, for
  `GetStoreByAddress`, the `keyword` parameter are forwarded, with the
  worker-minted token added as the `token` query parameter and
  `Authorization: Bearer …` header.
- **Rate limiting:** the route passes through the `TOKEN_LIMITER`
  ratelimits binding (`429` when exceeded). The binding is enforced at
  runtime: if it is not configured, proxy routes fail closed with
  `503 {error:"rate_limiter_not_configured"}` (only the explicit
  local-dev opt-in `ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1|true` enables the
  per-isolate fallback — see "Rate limiting" below).
- **No credential leaks:** token-mint and upstream-transport failures
  return a generic `502 {error:"upstream request failed"}` — no token,
  `mid_v`, or upstream URL ever appears in a response. The worker logs
  nothing; keep it that way (never log request URLs or headers — the
  injected 711 token travels in the upstream query string).

## Secrets

| Secret | Purpose |
|---|---|
| `MALL_KEY` | LoveFood mall AES key (app-wide constant, per OPENPOINT version; maintainer value) |
| `MID` / `GID` | This worker's own OPENPOINT member identifiers; used to mint/cache the worker's 711 access token |
| `PROXY_KEY` | Shared caller key; clients send it as `X-Duskdeal-Proxy-Key` (CLI env `DUSKDEAL_PROXY_KEY`). Use the same value on the pxmart worker. |

Set them with Wrangler from this directory (values are read from your
local credential files; type/paste them only into Wrangler's own prompt
on your machine — never into chat, issues, or git):

```bash
cd workers/711-proxy
npx wrangler secret put MALL_KEY
npx wrangler secret put MID
npx wrangler secret put GID
npx wrangler secret put PROXY_KEY   # openssl rand -hex 32
```

Equivalently, secrets can be set via the Cloudflare dashboard
(Worker → Settings → Variables) or a Cloudflare MCP secret tool if you
use one — same secret names, same values, never via chat.

Where the values come from:

- **`MALL_KEY`** is an AES key string embedded in the OPENPOINT Android
  app (`tw.net.pic.m.openpoint`, native `StringAdapter` ordinal 15).
  The CLI bundles the same value as `_DEFAULT_MALL_KEY`; the maintainer
  refreshes it per app version with `scripts/extract_mall_key.py`
  (see that script / `adapters/seven_eleven_tw/README.md`). You only
  need to re-extract when OPENPOINT ships a new native library and
  token generation starts failing.
- **`MID` / `GID`** are per-account: the worker acts as its own
  OPENPOINT member toward LoveFood, minting its own short-lived
  (~10 minute) access tokens server-side. Obtain your own pair once,
  locally, via any of the CLI's import paths (no value should ever be
  pasted into chat, issues, or git):

  ```bash
  duskdeal setup import --from-device        # adb + su -> SharedPreferences (recommended)
  duskdeal setup import --prefs <prefs dir>  # same, from pulled XML files
  duskdeal setup import --har <capture.har>  # decrypts captured mid_v
  duskdeal setup import --mid '<MID>' --gid '<GID>'
  ```

  This writes your local `mall.env` containing all three values — the
  source for the secrets above. (`setup login` alone is **not**
  sufficient: web account pages expose GID but never MID.) Anyone who
  can call your proxy with a valid `PROXY_KEY` can query data as that
  member, so protect the key; rotating to another account's pair is
  just a secret update.
- **`PROXY_KEY`** generation: `openssl rand -hex 32`. The shipped CLI
  bundles the same value as a public client key (`DEFAULT_PROXY_KEY`
  in `adapters/proxy_client.py`; env `DUSKDEAL_PROXY_KEY` overrides,
  `""` sends no header) — abuse control is the worker rate limiter,
  and rotation requires a CLI release. Setting it is mandatory in
  production; unset means "open proxy" (dev only).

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
closed with `503 {error:"rate_limiter_not_configured"}` and never touch
an upstream (`/health` is unaffected), so a mis-deployment cannot
silently degrade to weaker limiting. The only escape hatch is the
explicit local-development opt-in env var
`ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1` (or `=true`), which enables the
per-isolate in-memory fallback limiter for `wrangler dev` — **never
set it in production**. If the binding is missing from `wrangler.toml`
or failed to provision, do not deploy (a paid plan may be needed for
the binding).

> If the account/plan cannot provision the ratelimits binding, stop —
> do not deploy without it.

## Deploy

Prerequisites: a Cloudflare account, Node.js 20+, and Wrangler
(`npx wrangler@4 …` works without a global install).

**Deployment checklist — do not deploy unless every item holds:**

1. All four secrets are set (above), including `PROXY_KEY`.
2. The `TOKEN_LIMITER` `[[ratelimits]]` binding is present in
   `wrangler.toml` and provisioned on the account (see "Rate limiting"
   above — if the account's plan cannot provision it, stop here).
3. Note on exposure: `wrangler.toml` currently sets `workers_dev = true`
   with a comment that a **custom-domain route should replace
   `workers.dev` before public distribution**. Until then, `PROXY_KEY`
   plus the fail-closed limiter are the compensating controls.

```bash
cd workers/711-proxy
npx wrangler deploy
```

### Verify after deploying

Print only keys/status — never response bodies that could contain
anything credential-adjacent, and never the secrets themselves:

```bash
BASE=https://duskdeal-711-proxy.<your-subdomain>.workers.dev

curl -s $BASE/health                                   # {"ok":true}
curl -s -o /dev/null -w '%{http_code}\n' -X POST $BASE/token -d '{}'   # 404 (retired)

# Without the key (expect 401):
curl -s -o /dev/null -w '%{http_code}\n' -X POST $BASE/proxy/711/GetNearbyStoreList \
  -H 'Content-Type: application/json' -d '{}'

# With the key (expect isSuccess true):
curl -s -X POST $BASE/proxy/711/GetNearbyStoreList \
  -H "X-Duskdeal-Proxy-Key: $DUSKDEAL_PROXY_KEY" -H 'Content-Type: application/json' \
  -d '{"CurrentLocation":{"Latitude":25.033,"Longitude":121.565},"SearchLocation":{"Latitude":25.033,"Longitude":121.565}}' \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(sorted(d), d.get('isSuccess'))"
```

The shipped CLI bundles this worker's URL
(`https://duskdeal-711-proxy.siuwai.workers.dev`) and the shared proxy
key as defaults, so proxy mode works out of the box with no env vars
(proxy-first for download-and-go users). To point the CLI at a
self-hosted deployment instead, override via env:

```bash
export DUSKDEAL_711_PROXY_URL=https://<your-711-worker-origin>
export DUSKDEAL_PROXY_KEY=<the PROXY_KEY value>
duskdeal nearby --lat <lat> --lng <lng> --chain seven-eleven-tw
```

Setting `DUSKDEAL_711_PROXY_URL=""` disables the proxy (explicit
opt-out). End users with local credentials (`setup import`/`login`,
env, or `mall.env`) keep using login mode regardless of the proxy —
login is retained for users who don't want a third-party relay.

Once this worker is verified live and the CLI points at it, the old
single `duskdeal-token-broker` worker can be removed Cloudflare-side
(that removal is deliberately **not** part of the repo split).

## Tests

```bash
/tmp/opencode/node/bin/node --test workers/711-proxy/test/proxy.test.mjs
# or, where node is installed:
node --test workers/711-proxy/test/proxy.test.mjs
```

`test/proxy.test.mjs` (node:test, mocked `fetch`) covers the endpoint
whitelist (exported `isAllowed711Endpoint`), proxy-key allow/deny
(exported `checkProxyKey`, `401 invalid_proxy_key`), the rate-limit
binding (present → `429`, missing → fail-closed `503`, local-dev
opt-in `1`/`true`), client-token stripping and worker-token injection,
`/token` retirement (`404`, including the pxmart route this worker does
not own), upstream status/body passthrough, and the no-credential-leak
invariant on token-mint and upstream fetch failures (generic `502`, no
token/`mid_v`/URL).

## Operations

- **Rotate mall secrets** (new key after an app update, or a new
  MID/GID pair): re-extract/import as above, `npx wrangler secret put
  <NAME>` here, verify with the curls above, then release a CLI with
  the refreshed `_DEFAULT_MALL_KEY` if the key rotated.
- **Rotate `PROXY_KEY`:** generate a new value (`openssl rand -hex 32`),
  `npx wrangler secret put PROXY_KEY` on **both** workers, and ship a
  CLI release with the new bundled `DEFAULT_PROXY_KEY` (users can
  override meanwhile via `DUSKDEAL_PROXY_KEY`). The old key stops
  working the moment the secret changes; stale CLIs get `401` (with an
  error naming `DUSKDEAL_PROXY_KEY`) until updated — there is no grace
  period, so coordinate the rollout.
- **Abuse response:** tighten the binding limit, attach a custom
  domain + WAF rule, rotate `PROXY_KEY`, and/or rotate the MID/GID
  pair. Worker-minted access tokens expire in ~10 minutes and never
  leave the worker, which bounds the value of anything a caller
  harvests.
- **Local dev:** `npx wrangler dev` with a local `.dev.vars` file
  (`MALL_KEY=…` etc., gitignored) — never commit real secrets. Without
  a ratelimits binding locally, set `ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1`
  in `.dev.vars` to opt into the per-isolate fallback limiter (without
  it proxy routes return `503 rate_limiter_not_configured`); that
  opt-in — like an unset `PROXY_KEY` — must never reach production.
