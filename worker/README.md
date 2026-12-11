# duskdeal token broker (self-hosting guide)

The broker is a tiny Cloudflare Worker that holds the LoveFood mall
credentials server-side and hands out short-lived (~10 minute) access
tokens to `duskdeal-cli`. This is the same model Friendly-Cat uses for
its website (their worker additionally gates browsers behind a
Turnstile check; a CLI cannot solve a browser captcha, so this broker
relies on short token lifetime + rate limiting instead).

```text
duskdeal-cli ──POST /token──▶ this Worker ──exchange/refresh──▶ lovefood.openpoint.com.tw
     │                              │  secrets: MALL_KEY, MID, GID    ▲
     └──────── business APIs (Bearer) ────────────────────────────────┘
```

The RefreshToken **never leaves the worker**. Business data always flows
directly between the CLI and LoveFood; only token minting is centralized.

## Endpoints

| Route | Method | Description |
|---|---|---|
| `/token` | POST | Returns `{access_token, expires_at, token_type}`. Mints via `mid_v` exchange on cache miss, renews via the stored RefreshToken when the cached access token expires. |
| `/health` | GET | `{ok: true}` |

## Obtaining the three values

The worker needs `MALL_KEY`, `MID` and `GID` (as Cloudflare secrets).
They have different lifetimes and sources — please note the distinction:

### `MALL_KEY` — app-wide constant (maintainer refreshes per app version)

An AES key string embedded in the OPENPOINT Android app
(`tw.net.pic.m.openpoint`, in the native `StringAdapter` table inside
`libapp-core-utils.so`, ordinal 15). Every install of the same app
version shares it; the CLI bundles it as `_DEFAULT_MALL_KEY` and the
broker uses the same value as a secret.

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

### `MID` / `GID` — the maintainer's own member identifiers

Unlike the mall key, these are **per-account**: the broker acts as the
maintainer's own OPENPOINT member toward LoveFood (exactly what
Friendly-Cat's worker does for its visitors). Use a dedicated account
if you care about separation; anyone who can call your broker can mint
tokens as that member, so protect the endpoint (rate limiting below)
and be aware the upstream may rate-limit/ban an abused pair — rotating
to another account's pair is just a secret update.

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
source for the secrets below. (`setup login` alone is **not**
sufficient: web account pages expose GID but never MID.)

## Deploy

Prerequisites: a Cloudflare account, Node.js 20+, and Wrangler
(`npx wrangler@4 …` works without a global install).

```bash
cd worker

# Secrets — values are read from your local mall.env; type/paste them
# only into Wrangler's own prompt on your machine, never into chat:
npx wrangler secret put MALL_KEY
npx wrangler secret put MID
npx wrangler secret put GID

npx wrangler deploy
# -> https://duskdeal-token-broker.<your-subdomain>.workers.dev
```

Verify (print only keys/status, not the token itself):

```bash
curl -s https://<your-broker>/health
curl -s -X POST https://<your-broker>/token -H 'Content-Type: application/json' -d '{}' \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(sorted(d), bool(d.get('access_token')))"
```

Then point the CLI at it and release:

1. Set `_DEFAULT_TOKEN_BROKER_URL` in
   `adapters/seven_eleven_tw/auth.py` to the deployed URL.
2. Run the test suite (`pytest -q`) and a zero-config smoke test from a
   directory/HOME without `mall.env`:
   `duskdeal nearby --lat <lat> --lng <lng> --chain seven-eleven-tw`
   (expect `stock_source: "live"`, no warnings).

End users overriding with `DUSKDEAL_711_TOKEN_URL` (or local
credentials in env/`mall.env`, which always take precedence) are
unaffected.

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

The worker calls `env.TOKEN_LIMITER.limit({ key: ip })` before minting
and returns 429 when exceeded; an in-isolate limiter remains as a
fallback when the binding is absent. Counting is per Cloudflare
location and approximate — a best-effort guard, not a hard cap. Adjust
`limit`/`period` in `wrangler.toml` and redeploy to taste. For a hard
edge limit, attach a custom domain to the worker and add a zone-level
rule (Dashboard → your zone → Security → WAF → Rate limiting rules:
path contains `/token`, client-IP based, e.g. 60/60s → Block).

## Operations

- **Rotate mall secrets** (new key after an app update, or a new
  MID/GID pair): re-extract as above, `npx wrangler secret put <NAME>`
  here, then release a CLI with the refreshed `_DEFAULT_MALL_KEY`
  (MID/GID in users' local `mall.env` keep working when only the key
  rotates — key and pair must simply match upstream's current
  expectations; if exchange starts failing, update both).
- **Cloudflare API tokens** used for deployment are management-only:
  rotate/delete them after deploying. The worker runs on its own
  secrets and needs no API token at runtime.
- **Abuse response:** tighten the binding limit, add a custom-domain
  WAF rule, or rotate the MID/GID pair. Access tokens expire in
  ~10 minutes, which bounds the value of anything a caller harvests.
- **Local dev:** `npx wrangler dev` with a local `.dev.vars` file
  (`MALL_KEY=…` etc., gitignored) — never commit real secrets.
