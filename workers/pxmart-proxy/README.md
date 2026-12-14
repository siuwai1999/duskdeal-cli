# duskdeal-pxmart-proxy (PX Mart data proxy worker)

Cloudflare Worker holding the PX Pay credential server-side; it forwards the PX Mart store-list request and returns the upstream JSON unchanged. It is the PX Mart half of the former combined `duskdeal-token-broker` worker, split out per adapter: 7-ELEVEN has its own worker (`workers/711-proxy/`, deployed as `duskdeal-711-proxy`). The two share only the caller-key value (`PROXY_KEY` / CLI env `DUSKDEAL_PROXY_KEY`).

> [!NOTE]
> Retirement ordering: deploy and verify this worker (after the 711 worker is verified live), point the CLI at it, then — once both new workers are verified — delete the old `duskdeal-token-broker` worker Cloudflare-side (a separate step, not part of this repo change).

```text
duskdeal-cli ──GET /proxy/pxmart/store──▶ this Worker ──▶ alb.pxpay.com.tw (server-side PX Pay token header)
             ◀──────────── upstream JSON, unchanged ──────┘
```

## Routes

| Route | Method | Auth | Description |
|---|---|---|---|
| `/health` | GET | none | `{ok: true}` |
| `/proxy/pxmart/store` | GET | proxy key | Calls `https://alb.pxpay.com.tw/px-foodmap/app/store` with the server-side `PXMART_TOKEN` (`token` header, `User-Agent: PxPay/8.1.5`); returns the upstream status and body unchanged. The whole nationwide store list — no filtering. |
| everything else (incl. `/proxy/711/*`, `/token`) | any | — | `404` — those routes belong to the 711 worker / are retired. |

Wrong method on a matched path returns `405 {error:"method_not_allowed"}`: non-GET on `/proxy/pxmart/store` and non-GET on `/health`.

Security properties, enforced by the worker itself:

- **Caller key:** when `PROXY_KEY` is set, the proxy route requires a matching `X-Duskdeal-Proxy-Key` header (mismatch or missing → `401 invalid_proxy_key`); `/health` never requires it.
- **No caller credential:** the caller sends no upstream credential; the server-side `PXMART_TOKEN` is injected as the upstream `token` header and never returned to callers (the caller's proxy key is not forwarded upstream either).
- **Rate limiting:** proxied via the `TOKEN_LIMITER` binding (`429` when exceeded); missing binding fails closed with `503 {error:"rate_limiter_not_configured"}` — see [Rate limiting](#rate-limiting).
- **No credential leaks:** upstream-transport failures return a generic `502 {error:"upstream request failed"}` — no token or upstream URL in a response. The worker logs nothing; keep it that way.

> [!WARNING]
> `PROXY_KEY` unset = open proxy, local development only — never deploy that way; setting it is mandatory in production.

## Secrets

| Secret | Purpose |
|---|---|
| `PXMART_TOKEN` | Long-lived PX Pay app token for the store route (no expiry; treat like a password) |
| `PROXY_KEY` | Shared caller key, sent as `X-Duskdeal-Proxy-Key` (CLI env `DUSKDEAL_PROXY_KEY`); same value on the 711 worker |

Set them with Wrangler from this directory (paste values only into Wrangler's own prompt on your machine — never into chat, issues, or git):

```bash
cd workers/pxmart-proxy
npx wrangler secret put PXMART_TOKEN
npx wrangler secret put PROXY_KEY   # openssl rand -hex 32
```

Equivalently via the Cloudflare dashboard (Worker → Settings → Variables) or a Cloudflare MCP secret tool — same secret names and values, never via chat.

Where the values come from:

- **`PXMART_TOKEN`** — the PX Pay *app* token (the `token` header issued to the native app). Obtain the worker account's own token as CLI users do — interactively via `python -m adapters.pxmart_tw.auth login`, or copied from your own PX Pay app traffic (`DUSKDEAL_PXMART_TOKEN` in your local env / `pxmart.env` is exactly this value). Web-login tokens (`loginJWTtoken`) are **not** accepted by this endpoint. The token has no `exp` and is not revoked by logout, so treat it as a long-lived password: it lives only in the worker secret, and the worker returns only store JSON — never the token (or anything derived from it) to callers.
- **`PROXY_KEY`** — generate with `openssl rand -hex 32`. The shipped CLI bundles it as a public client key (`DEFAULT_PROXY_KEY` in `adapters/proxy_client.py`; env `DUSKDEAL_PROXY_KEY` overrides, `""` sends no header) — abuse control is the worker rate limiter, and rotation requires a CLI release.

## Rate limiting

A Workers `ratelimits` binding in `wrangler.toml` (not a dashboard WAF rule — `workers.dev` has no zone you own):

```toml
[[ratelimits]]
name = "TOKEN_LIMITER"
namespace_id = "1002"   # unique per account; don't reuse across workers (711 uses "1001")

[ratelimits.simple]
limit = 60
period = 60             # only 10 or 60 allowed
```

The worker calls `env.TOKEN_LIMITER.limit({ key: ip })` on the proxy route before any upstream work and returns `429` when exceeded. Counting is per Cloudflare location and approximate — a best-effort guard, not a hard cap. **The binding is required and enforced at runtime:** if `TOKEN_LIMITER` is not configured, the proxy route fails closed with `503 {error:"rate_limiter_not_configured"}` and never touches upstream (`/health` is unaffected), so a mis-deployment cannot silently degrade to weaker limiting. The only escape hatch is the local-dev opt-in `ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1` (or `=true`), enabling the per-isolate in-memory fallback for `wrangler dev` — **never set it in production**.

> [!WARNING]
> If the binding is missing from `wrangler.toml` or failed to provision, stop — do not deploy without it (a paid plan may be needed for the binding).

## Deploy

Prerequisites: a Cloudflare account, Node.js 20+, and Wrangler (`npx wrangler@4 …` works without a global install).

**Deployment checklist — do not deploy unless every item holds:**

1. Both secrets are set (above), including `PROXY_KEY`.
2. The `TOKEN_LIMITER` `[[ratelimits]]` binding is present in `wrangler.toml` and provisioned on the account (see [Rate limiting](#rate-limiting) — if the plan cannot provision it, stop here).
3. Exposure note: `wrangler.toml` sets `workers_dev = true` with a comment that a **custom-domain route should replace `workers.dev` before public distribution**. Until then, `PROXY_KEY` plus the fail-closed limiter are the compensating controls.

```bash
cd workers/pxmart-proxy
npx wrangler deploy
```

### Verify after deploying

Print only keys/status — never response bodies that could contain anything credential-adjacent, and never the secrets themselves:

```bash
BASE=https://duskdeal-pxmart-proxy.<your-subdomain>.workers.dev

curl -s $BASE/health                                   # {"ok":true}

# Without the key (expect 401):
curl -s -o /dev/null -w '%{http_code}\n' $BASE/proxy/pxmart/store

# With the key (expect code 0 and a store list):
curl -s $BASE/proxy/pxmart/store -H "X-Duskdeal-Proxy-Key: $DUSKDEAL_PROXY_KEY" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(sorted(d), len(d['result']['store']))"
```

The shipped CLI bundles this worker's URL (`https://duskdeal-pxmart-proxy.siuwai.workers.dev`) and the shared proxy key as defaults, so proxy mode works out of the box with no env vars (for download-and-go users with no local credentials, proxy is the effective path). To point the CLI at a self-hosted deployment instead:

```bash
export DUSKDEAL_PXMART_PROXY_URL=https://<your-pxmart-worker-origin>
export DUSKDEAL_PROXY_KEY=<the PROXY_KEY value>
duskdeal nearby --lat <lat> --lng <lng> --chain pxmart-tw
```

Setting `DUSKDEAL_PXMART_PROXY_URL=""` disables the proxy (explicit opt-out). End users with a local PX Pay token keep using login mode regardless of the proxy — login is retained for users who don't want a third-party relay.

## Tests

```bash
/tmp/opencode/node/bin/node --test workers/pxmart-proxy/test/proxy.test.mjs
# or, where node is installed:
node --test workers/pxmart-proxy/test/proxy.test.mjs
```

`test/proxy.test.mjs` (node:test, mocked `fetch`) covers: the store route with the server token header + PxPay UA (and the proxy key not forwarded); proxy-key allow/deny (`401 invalid_proxy_key`); the rate-limit binding (present → `429`, missing → fail-closed `503`, local-dev opt-in `1`/`true`); upstream status/body passthrough; the no-credential-leak invariant on fetch failure (generic `502`, no token/URL); and unknown routes (`404`, including 711 routes this worker does not own).

## Operations

- **Rotate `PXMART_TOKEN`:** log in again as the worker account (`python -m adapters.pxmart_tw.auth login`, or capture a fresh app token), `npx wrangler secret put PXMART_TOKEN`, and re-run the verification curls above. Callers are unaffected (the token never reaches them). Rotate immediately if the value was ever pasted anywhere — it does not expire on its own.
- **Rotate `PROXY_KEY`:** generate a new value (`openssl rand -hex 32`), `npx wrangler secret put PROXY_KEY` on **both** workers, and ship a CLI release with the new bundled `DEFAULT_PROXY_KEY` (users can override meanwhile via `DUSKDEAL_PROXY_KEY`). The old key stops working the moment the secret changes; stale CLIs get `401` (error naming `DUSKDEAL_PROXY_KEY`) until updated — no grace period, so coordinate the rollout.
- **Abuse response:** tighten the binding limit, attach a custom domain + WAF rule, rotate `PROXY_KEY`, and/or rotate `PXMART_TOKEN`.
- **Local dev:** `npx wrangler dev` with a local `.dev.vars` file (`PXMART_TOKEN=…` etc., gitignored) — never commit real secrets. Without a ratelimits binding locally, set `ALLOW_LOCAL_RATE_LIMIT_FALLBACK=1` in `.dev.vars` for the per-isolate fallback limiter (without it the proxy route returns `503 rate_limiter_not_configured`); that opt-in — like an unset `PROXY_KEY` — must never reach production.
