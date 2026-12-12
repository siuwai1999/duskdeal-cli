# duskdeal-cli

An AI-friendly CLI for discovering discounted and near-expiry food across
convenience stores in Taiwan. All commands emit a single JSON object
(`schema_version: 1`), success on stdout, errors on stderr.

## Quick start (zero-config, public broker)

A maintainer-hosted token broker is already deployed and set as the CLI's
bundled default, so end users need **no credentials at all**:

```bash
# One-line install (uv tool; pipx works too):
#   pipx install git+https://github.com/siuwai1999/duskdeal-cli
uv tool install git+https://github.com/siuwai1999/duskdeal-cli

duskdeal --version
duskdeal doctor            # offline self-check; add --live to probe upstreams

duskdeal nearby --address "高雄市鹽埕區大勇路106號" --limit 5 --compact
duskdeal nearby --lat 25.033 --lng 121.565 --chain seven-eleven-tw
duskdeal store seven-eleven-tw 280121 --lat 25.033 --lng 121.565
duskdeal nearby --lat 25.033 --lng 121.565 --chain family-mart-tw
duskdeal search "松"
```

The base install only needs `requests` — no `pytest`, and no
`cryptography` (the public-broker path above never touches it). The
`cryptography` dependency is an optional extra needed only for local
7-ELEVEN credentials (`setup login/import`, mall-credential token
generation):

```bash
uv tool install "duskdeal-cli[seven-eleven]"   # from PyPI, once published
# from this repo instead:
uv tool install "duskdeal-cli[seven-eleven] @ git+https://github.com/siuwai1999/duskdeal-cli"
```

> **venv note (development only):** create one venv per environment
> (host vs. container). Never share a `.venv` directory across a bind
> mount between host and container — its interpreter paths and Python
> versions differ. If `python3 -m venv` fails with an ensurepip error,
> either `sudo apt install python3-venv` first, or bootstrap pip with
> `python3 -m venv --without-pip .venv` + `get-pip.py`. Contributors:
> `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`.

## Use with an AI agent (SKILL.md)

This repo ships a `SKILL.md` at the root that teaches an AI agent the
command/output semantics `--help` cannot show (when to use
`nearby` vs `store`, why `total_qty: null` is not zero, discount
windows, token-saving `--limit`/`--compact` usage). Copy it into your
agent's skills directory as the `duskdeal` skill:

```bash
# Claude Code (user level; use .claude/skills/... for project level)
mkdir -p ~/.claude/skills/duskdeal && cp SKILL.md ~/.claude/skills/duskdeal/

# Codex
mkdir -p ~/.codex/skills/duskdeal && cp SKILL.md ~/.codex/skills/duskdeal/

# OpenCode (user level; use .opencode/skills/... for project level)
mkdir -p ~/.config/opencode/skills/duskdeal && cp SKILL.md ~/.config/opencode/skills/duskdeal/
```

Other agents with shell access can simply be pointed at this repo's
`SKILL.md` path — no MCP server or extra config is needed.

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
With none of these configured, 7-ELEVEN queries fail with an
`upstream_error` — there is no static catalog fallback; everything
runs against the live APIs.

FamilyMart needs no auth (`MapProductInfo`, live). Discounts are
per-chain (and, for 7-ELEVEN, per current time):

- **FamilyMart 友善食光**: near-expiry items are released from
  17:00, and any near-expiry item the APIs surface is 7折 — no
  time-based branching; returned products always carry
  `discount_rate: 0.7`.
- **7-ELEVEN i珍食** (Asia/Taipei): 65折 10:00–17:00 and
  20:00–03:00, 8折 19:00–19:59, and no discount window
  17:00–19:00 / 03:00–10:00. Outside a window, `discount_rate` and
  every `discounted_price` are `null` (never guessed).

## Prices (direct, online)

Stock endpoints carry codes/names/quantities only, so product prices
are filled in by direct lookups against each chain's official API
(never third-party static files), then `discounted_price` is
`round(price * discount_rate)` (half-up) using the chain's current
rate (see above; `null` outside any 7-ELEVEN window):

- **FamilyMart**: `GET app3.family.com.tw/api/familysearch/GetRetailSearchV2`
  with `keyword=product-<CMNO>` batched (50/call); name fallback
  matches exactly after stripping the 配貨 prefix. Conflicting
  prices are omitted (`price: null`), never guessed.
- **7-ELEVEN**: `GET www.7-11.com.tw/freshfoods/Read_Food_xml_hot.aspx`
  per fresh-food category (disk-cached for 24h, see below), matched by
  exact (then normalized-exact) product name.

Store catalogs are likewise online: FamilyMart's store list comes
from `POST family.map.com.tw/.../Select_StoreName`, 7-ELEVEN's from
LoveFood's `Master/FrontendStore/GetStoreByAddress`.

## On-disk cache

The CLI is a new process on every invocation, so in-process caches
cannot survive between runs. The slow-changing lookups are therefore
persisted under `~/.cache/duskdeal/` (override with
`DUSKDEAL_CACHE_DIR`; `$XDG_CACHE_HOME` is honoured):

| Data | TTL |
|---|---|
| FamilyMart nationwide store directory | 24h (then serve-stale + detached background refresh; synchronous refresh beyond a 7-day grace, stale fallback on failure) |
| 7-ELEVEN freshfoods price index | 24h (only complete fetches are persisted) |
| 7-ELEVEN store address/coordinates (by store number) | 30 days |
| Geocoding results (address → coordinates) | 90 days |
| 7-ELEVEN access token (broker or local; file mode 600) | until token expiry |

Pass `--no-cache` to `nearby`/`search`/`store` (or set
`DUSKDEAL_NO_CACHE=1`) to bypass the cache for one run and always
query live. `duskdeal doctor` reports the cache directory and entry
count. Stock quantities themselves are never cached — they are always
queried live.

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
# Location is --lat/--lng or --address (geocoded online; overrides lat/lng)
duskdeal nearby --lat 25.033 --lng 121.565 [--limit N]
duskdeal nearby --address "高雄市鹽埕區大勇路106號" [--limit N]

# Stock at one store
duskdeal store seven-eleven-tw 280121 --lat 25.033 --lng 121.565
duskdeal store family-mart-tw 019399 --address "高雄市鹽埕區大仁路59號"

# Search stores by name/address keyword (nationwide directory match;
# hits near the reference point also carry live stock fields)
duskdeal search "松" [--chain all] [--lat .. --lng ..] [--address ..] [--limit N]

# Token-saving output flags (all three commands above):
#   --compact       strip picture_url + latitude/longitude
#   --no-pictures   strip picture_url only

# Install self-check (offline; --live probes both upstreams)
duskdeal doctor [--live]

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

Failure semantics: if every selected chain fails upstream,
`nearby`/`search` emit a single `upstream_error` JSON on stderr and
exit 2 (no success JSON on stdout) — scripts can distinguish
"upstream down" from "no stock". Partial failures exit 0 with
per-chain warnings in the success payload. `--limit` must be >= 0;
`--limit 0` returns empty without querying upstream.

## Architecture

```text
duskdeal-cli
├── adapters/
│   ├── base.py            # AdapterError + Adapter descriptor contract
│   ├── registry.py        # auto-discovers adapters/*/stock.py by chain id
│   ├── seven_eleven_tw/
│   │   ├── auth.py        # exchange/refresh/broker token flow, mall.env loading,
│   │   │                  # prefs decoding, web-login helpers
│   │   ├── stock.py       # LoveFood nearby/detail (live only)
│   │   └── catalog.py     # 7-ELEVEN online catalog/prices (official APIs)
│   └── family_mart_tw/
│       ├── stock.py       # 友善食光 live stock (no auth)
│       └── catalog.py     # FamilyMart online catalog/prices (official APIs)
├── catalog/               # thin facades only: dispatch by chain id to
│   ├── stores.py          #   each adapter's own catalog.py (no per-chain
│   └── products.py        #   logic lives here)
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

## Adding a new chain

Chains are auto-discovered: `adapters.registry` scans every
`adapters/<name>/stock.py`, so adding one needs **no edits to `cli/`
or `catalog/`** — both stock and catalog handling live in the
adapter package. Create `adapters/<name>/stock.py` providing
(see `adapters/base.py` for the full contract):

- `nearby_stock(lat, lng)` and `store_stock(store_id, lat, lng)`
- an error class subclassing `adapters.base.AdapterError`
- optionally: `CHAIN` (defaults to the folder name with `_` → `-`),
  `DISPLAY_NAME`, `REQUIRES_COORDINATES` / `DEFAULT_COORDINATES`,
  and the `search_stores` / `nearby_with_warnings` /
  `store_with_warnings` hooks for chain-specific search or fallback
  policy.

And `adapters/<name>/catalog.py` for its online catalog/prices:
direct-upstream `list_stores` / `search_stores` / `get_store` /
`lookup_product` / `get_product_by_id` functions (all fail-soft),
plus `enrich_products(products, session=None)` to fill
`price` / `discounted_price` / `picture_url` on stock products and
a `format_catalog_product` hook. There is no static catalog — do
not add pre-generated data files; call the chain's official APIs.
A chain without catalogs can omit the file.

The new chain immediately appears in `--chain` choices for
`nearby` / `store` / `search` and in `catalog` lookups. (The
`setup` credential commands remain 7-ELEVEN-specific; a chain that
needs its own credential import can add its own hook later.)

## API notes

### FamilyMart Taiwan （友善食光）
- `POST https://stamp.family.com.tw/api/maps/MapProductInfo` — no auth,
  fixed `ProjectCode: "202106302"`, stock syncs ~30 min, 70% off.
- Prices: `GET https://app3.family.com.tw/api/familysearch/GetRetailSearchV2?keyword=product-<CMNO>,...&languageCode=zh-TW`
  (batched, exact-match only; name fallback strips the 配貨 prefix).
  Store list: `POST https://family.map.com.tw/famiport/api/dropdownlist/Select_StoreName`
  with `{"store": ""}` (its `pkeynew` id is not always the stock
  API's `oldPKey`: merged search hits carry the stock id, far hits
  carry `pkeynew`, and `store` accepts either — `pkeynew` is
  resolved back via the catalog entry's coordinates/name).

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
- i珍食 discount windows (Asia/Taipei): 65折
  10:00–17:00 / 20:00–03:00, 8折 19:00–19:59; outside these windows
  `discount_rate` / `discounted_price` are `null`.
- Stock payloads carry no address/coordinates/timestamp.
  Address + coordinates are enriched online via
  `GetStoreByAddress` (by store number), and `updated_at` is the
  Asia/Taipei retrieval time of the live snapshot. (No `phone`
  field is emitted for either chain — it is not used.)
- Without any live source, queries fail (`upstream_error`); there is
  no static fallback. Store name/address search uses
  `Master/FrontendStore/GetStoreByAddress` (keyword query param).

## Development

```bash
# Tests (no network, no credentials needed)
.venv/bin/pytest -q

# Maintainer tools
.venv/bin/python scripts/extract_mall_key.py --split-apk test/split_config.arm64_v8a.apk --har <capture.har>
node --check worker/src/index.js   # Worker syntax (or deploy with wrangler)
```

## Roadmap

1. [x] 7-ELEVEN adapter (live only, direct prices) and FamilyMart adapter
2. [x] `nearby` / `store` / `search` commands, store & product catalogs
3. [x] Credential imports (HAR, prefs/device, manual) and interactive web login (GID)
4. [x] Public token broker deployed as bundled default (zero-config users)
5. [ ] Custom domain for the broker + zone-level WAF rate limiting rule
6. [ ] Support for other chains
