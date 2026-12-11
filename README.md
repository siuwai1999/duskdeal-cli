# duskdeal-cli

An AI-friendly CLI for discovering discounted and near-expiry food across
convenience stores in Taiwan. All commands emit a single JSON object
(`schema_version: 1`), success on stdout, errors on stderr.

## Quick start (zero-config, public broker)

A maintainer-hosted token broker is already deployed and set as the CLI's
bundled default, so end users need **no credentials at all**:

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/duskdeal nearby --lat 25.033 --lng 121.565 --chain seven-eleven-tw
.venv/bin/duskdeal store seven-eleven-tw 280121 --lat 25.033 --lng 121.565
.venv/bin/duskdeal nearby --lat 25.033 --lng 121.565 --chain family-mart-tw
.venv/bin/duskdeal search "松"
```

> **venv note:** create one venv per environment (host vs. container).
> Never share a `.venv` directory across a bind mount between host and
> container — its interpreter paths and Python versions differ. If
> `python3 -m venv` fails with an ensurepip error, either
> `sudo apt install python3-venv` first, or bootstrap pip with
> `python3 -m venv --without-pip .venv` + `get-pip.py`.

## How 7-ELEVEN live stock works

LoveFood's API (`lovefood.openpoint.com.tw`) needs a short-lived
AccessToken (~10 min). Tokens are minted by exchanging an encrypted
member token (`mid_v`) at `POST /LoveFood/api/v1/auth/exchange`;
business calls then use `Authorization: Bearer` (also `?token=`), renewed
via `POST /v1/auth/refresh`. The CLI obtains tokens in this precedence
order (first configured source wins):

1. `DUSKDEAL_711_ACCESS_TOKEN` — a still-valid AccessToken copied from
   your own app traffic (JWT; expiry is checked).
2. **Local credentials** (environment or `mall.env`, see below):
   a captured `mid_v`, a RefreshToken, or mall credentials
   (`MALL_KEY` + your own `MID`/`GID`) used to generate a fresh `mid_v`
   via AES-GCM exactly like the app's `oa.pb.b(..., true)` path.
3. **Token broker** (bundled default, maintainer-hosted): the broker in
   `worker/` holds the mall credentials + RefreshToken server-side and
   hands out only short-lived access tokens. Set
   `DUSKDEAL_711_TOKEN_URL` to use a different broker, or to `""` to
   disable the bundled default.
4. **Static fallback**: GitHub Pages store catalog (locations only, no
   stock; responses carry `stock_source: "static_catalog"` + a warning).

FamilyMart needs no auth (`MapProductInfo`, live). Both chains apply a
70% discount rate to near-expiry items.

## One-time setup for your own credentials (optional)

With the public broker you can skip setup entirely. If you prefer your
own credentials (or the broker is down), import your MID/GID once —
they are stable for your account and stored in a gitignored `mall.env`
(`~/.config/duskdeal/mall.env`, or `./mall.env` if it exists; the auth
layer loads it automatically, chmod 600):

| Method | Command | Requirements |
|---|---|---|
| SharedPreferences (no capture) | `duskdeal setup import --from-device` / `--prefs <dir>` | rooted device; decodes the app's stored MID/GID locally with the bundled local-SP key |
| Packet capture | `duskdeal setup import --har <file.har>` | Reqable/mitm with system CA; decrypts a captured `mid_v` (or reads the AccessToken JWT claims) |
| Manual values | `duskdeal setup import --mid <MID> --gid <GID>` | values obtained any legitimate way (e.g. Frida dump, see below) |
| Pasted token | `duskdeal setup import --mid-v '<mid_v or URL>'` / `--access-token '<jwt>'` | a fresh token copied from your own app traffic (`mid_v` is single-use per exchange endpoint, so capture right before importing) |

> **Web login limitation:** `duskdeal setup login` (interactive
> mobile + password + captcha + SMS OTP against
> `www.openpoint.com.tw`) successfully logs in and finds your **GID**
> (it is rendered on the account page), but **MID is not exposed on any
> web page** — web login alone cannot complete the import. It currently
> ends with guidance to use one of the methods above for MID. The
> password is read via `getpass` and never stored.

Refreshing the mall key: it is an app-wide constant bundled with the CLI
(StringAdapter ordinal 15 in OPENPOINT 5.76.0's
`libapp-core-utils.so`). Maintainers refresh it with
`scripts/extract_mall_key.py` when the app updates (see
`worker/README.md`); your imported MID/GID keep working with a new key.

Check configuration any time (sources/lengths only, never values):

```bash
duskdeal setup show
```

## Self-hosting the token broker

See [`worker/README.md`](worker/README.md) for the full maintainer guide:
how to obtain the three values (`MALL_KEY`, `MID`, `GID`), deploy the
Cloudflare Worker, set secrets, configure rate limiting, and rotate
secrets when the app updates.

## Usage

```bash
# Nearby discounted items (both chains; --chain seven-eleven-tw|family-mart-tw|all)
duskdeal nearby --lat 25.033 --lng 121.565 [--limit N]

# Stock at one store
duskdeal store seven-eleven-tw 280121 --lat 25.033 --lng 121.565
duskdeal store family-mart-tw 019399 --lat 25.033 --lng 121.565

# Search stores by name/address keyword
duskdeal search "松" [--chain all] [--lat .. --lng ..] [--limit N]

# Credential setup / status
duskdeal setup login        # interactive web login (GID only, see above)
duskdeal setup import ...   # --har | --mid-v | --access-token | --prefs | --from-device | --mid+--gid
duskdeal setup show
```

Output format (`nearby` example):

```json
{
  "schema_version": 1,
  "command": "nearby",
  "query": {"lat": 25.033, "lng": 121.565, "chain": "all"},
  "stores": [ { "chain": "...", "store_id": "...", "total_qty": 0,
                "categories": [...], "stock_source": "live", ... } ],
  "warnings": []
}
```

## Architecture

```text
duskdeal-cli
├── adapters/
│   ├── seven_eleven_tw/
│   │   ├── auth.py        # exchange/refresh/broker token flow, mall.env loading,
│   │   │                  # prefs decoding, web-login helpers
│   │   └── stock.py       # LoveFood nearby/detail (live) + static fallback
│   └── family_mart_tw/
│       └── stock.py       # 友善食光 live stock (no auth)
├── catalog/               # static store/product reference data
│   ├── stores.py
│   └── products.py
├── cli/
│   ├── main.py            # entry point (duskdeal)
│   ├── nearby.py / store.py / search.py
│   └── setup_cmd.py       # setup import/login/show
├── output/json.py         # schema_version'd JSON output (errors to stderr)
├── scripts/
│   ├── extract_mall_key.py      # maintainer: refresh bundled keys from APK
│   └── frida_dump_mid_gid.js    # maintainer/user: dump MID/GID at runtime (root)
├── worker/                # Cloudflare token broker (see worker/README.md)
│   ├── wrangler.toml
│   └── src/index.js
└── tests/
```

## API notes

### FamilyMart Taiwan （友善食光）
- `POST https://stamp.family.com.tw/api/maps/MapProductInfo` — no auth,
  fixed `ProjectCode: "202106302"`, stock syncs ~30 min, 70% off.

### 7-ELEVEN Taiwan （i珍食）
- API: `https://lovefood.openpoint.com.tw/LoveFood/api/...`, called
  directly by the CLI (never through Friendly-Cat's
  `proxy.friendlycat.app`). Business endpoints:
  `Search/FrontendStoreItemStock/GetNearbyStoreList`,
  `.../GetStoreDetail`, `Master/FrontendItemCategory/GetList`
  (categories ride along in stock responses, not re-fetched here).
- Auth flow: `mid_v` → `POST v1/auth/exchange {UniopenMemberToken}` →
  AccessToken (~10 min JWT) + RefreshToken → `POST v1/auth/refresh` on
  401; one re-exchange is attempted if refresh fails.
- `mid_v` generation (local mode): AES-GCM, key = first 32 bytes of the
  mall-key string (zero-padded), IV = first 12 bytes, payload
  `{"MID_V":"","TimeStamp":"<Taipei now>","MID":<MID>,"GID":<GID>,"VCode":""}`,
  base64url without padding — matching the app's `oa.pb.b("", "", true)`
  used by `ILoveFoodActivity` (verified end-to-end against 5.76.0).
- Account/password login cannot mint a LoveFood token: exchange accepts
  only the encrypted member token (validation rejects account/password
  fields; dummy tokens fail upstream decryption). OPENPOINT web login
  (captcha + OTP) yields a web session that exposes GID but not MID.
- Credential env vars (also read from `mall.env`; real env wins):
  `DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN` (captured `mid_v`),
  `DUSKDEAL_711_MALL_KEY`/`MID`/`GID` (plain `MALL_KEY`/`MID`/`GID` also
  accepted; mall key falls back to the bundled constant),
  `DUSKDEAL_711_REFRESH_TOKEN`, `DUSKDEAL_711_ACCESS_TOKEN`,
  `DUSKDEAL_711_LOCAL_SP_KEY` (prefs decoding; bundled default exists),
  `DUSKDEAL_711_TOKEN_URL` (broker; `""` disables the bundled default).
- Nearby-list categories are summaries (name/qty, no item list);
  item-level products come from `GetStoreDetail`.
- Without any live source, falls back to the static store catalog
  (7,426 stores on GitHub Pages, locations only).

## Development

```bash
# Tests (no network, no credentials needed)
.venv/bin/pytest -q

# Maintainer tools
.venv/bin/python scripts/extract_mall_key.py --split-apk test/split_config.arm64_v8a.apk --har <capture.har>
node --check worker/src/index.js   # Worker syntax (or deploy with wrangler)
```

## Roadmap

1. [x] 7-ELEVEN adapter (live + static fallback) and FamilyMart adapter
2. [x] `nearby` / `store` / `search` commands, store & product catalogs
3. [x] Credential imports (HAR, prefs/device, manual) and interactive web login (GID)
4. [x] Public token broker deployed as bundled default (zero-config users)
5. [ ] Custom domain for the broker + zone-level WAF rate limiting rule
6. [ ] Support for other chains
