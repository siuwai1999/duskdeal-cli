# 7-ELEVEN Taiwan adapter (i珍食)

Chain id: `seven-eleven-tw`. Live stock only, declared in `MODE_HANDLERS` and tried in order, falling back only when auth is missing/expired:

- **login** — direct against 7-ELEVEN's official APIs with a locally obtained token.
- **proxy** — whitelisted business-data requests to the private data-proxy worker, which injects its own token server-side and returns the upstream JSON unchanged (no client token ever reaches the worker).

There is no static catalog fallback: without either mode, queries fail with `upstream_error` rather than fabricating stock-free listings.

| File | Contents |
|---|---|
| `auth.py` | Login-mode token exchange/refresh, `mall.env` loading, prefs decoding, web-login helpers, proxy URL resolution |
| `stock.py` | LoveFood nearby/detail stock queries + `MODE_HANDLERS` (`login`/`proxy`) (`CHAIN`, `DISPLAY_NAME = "7-ELEVEN"`, `DEFAULT_COORDINATES = (25.033, 121.565)` — Taipei City Hall) |
| `catalog.py` | Online store catalog + freshfoods prices, discount windows |

## Live stock

Upstream: `https://lovefood.openpoint.com.tw/LoveFood/api/…`

| Purpose | Endpoint |
|---|---|
| Nearby | `Search/FrontendStoreItemStock/GetNearbyStoreList` |
| One store | `Search/FrontendStoreItemStock/GetStoreDetail` |
| Store address/coords & keyword search (keyword as query param) | `Master/FrontendStore/GetStoreByAddress` |

Categories ride along in stock responses (`CategoryStockItems`); no separate category fetch is made. Nearby results carry category summaries (name/qty, **no item list** upstream); during enrichment (after `filter_zero`/`limit` slicing) each stocked store is backfilled from `GetStoreDetail` — in parallel, fail-soft — so products/names/prices are filled in, while `enrich=False` summaries remain category-only. Search merged near hits receive the same backfill after merging/slicing; near hits missing from the nearby list are resolved per store via `GetStoreDetail` (zero stock → `total_qty: 0`/`live`, failure → null + warning). `duskdeal store` still uses `GetStoreDetail` directly.

Stock payloads carry no address, coordinates, or timestamp: address + coordinates are enriched online via `GetStoreByAddress` (by store number), and `updated_at` is the Asia/Taipei retrieval time of the live snapshot. (No `phone` field is emitted for either chain — it is not used.)

## Discount windows (i珍食, Asia/Taipei)

| Time | Rate |
|---|---|
| 10:00–17:00, 20:00–03:00 | 65折 (`0.65`) |
| 19:00–19:59 | 8折 (`0.8`) |
| 17:00–19:00, 03:00–10:00 | no window — `discount_rate` and `discounted_price` are `null` (never guessed) |

See `catalog.current_discount_rate()`. Outside a window, prices are still shown; only the discounted price is `null`.

## Prices & catalog

- **Prices/pictures/codes:** `GetStoreDetail` `ItemList` fields (`ItemNo`/`Price`/`ItemImageUrl`) are primary for product `code`/`price`/`picture_url`. The freshfoods feed (`GET https://www.7-11.com.tw/freshfoods/Read_Food_xml_hot.aspx` per fresh-food category, matched by normalized-exact product name — NFKC-folded, case/whitespace/punctuation-insensitive; a feed price is used only when all matches agree on one valid price) fills only missing `price`/`picture_url` and never overwrites upstream values. `discounted_price = round(final_price * discount_rate)` (half-up, current window). The feed-by-name lookup has no product code, so `get_product_by_id` is unsupported (`None`); stock product codes come from `ItemNo`.
- **Stores:** `GetStoreByAddress` searched by address/name keyword or store number. There is no nationwide listing endpoint, so `list_stores()` returns `[]`.
- All catalog functions fail soft (`[]` / `None` / prices left `None`).

## Authentication

Modes (resolver order, fallback only on missing/expired auth): **login**, then **proxy**. `has_login_credentials()` (in `stock.py`, delegating to `auth.has_login_credentials()`) and `proxy_available()` (in `stock.py`, delegating to `auth.proxy_available()` / `auth.get_proxy_url()` — the single source of truth: env `DUSKDEAL_711_PROXY_URL` when present (even empty — empty disables, the opt-out), then mall.env, then the bundled `auth.SEVEN_ELEVEN_PROXY_URL` constant `https://duskdeal-711-proxy.siuwai.workers.dev`, so proxy mode works out of the box) report each mode's availability. Proxy is effectively first for download-and-go users with no local credentials; login mode is retained for users who opt out of the relay (`DUSKDEAL_711_PROXY_URL=""`).

### Login mode (local credentials, direct upstream)

LoveFood needs a short-lived AccessToken (~10 min JWT). Tokens are minted by exchanging an encrypted member token (`mid_v`) at `POST /LoveFood/api/v1/auth/exchange` (`{"UniopenMemberToken": …}` → AccessToken + RefreshToken), business calls use `Authorization: Bearer` (also `?token=`), renewed via `POST /LoveFood/api/v1/auth/refresh`; one re-exchange is attempted if refresh fails. A present-but-expired/rejected token raises `SevenElevenAuthExpired`, which lets the resolver fall back to proxy.

Token sources, in precedence order (first configured wins):

1. `DUSKDEAL_711_ACCESS_TOKEN` — a still-valid AccessToken copied from your own app traffic (expiry checked; expired → auth-expired, falls back to proxy).
2. **Local credentials** (environment or `mall.env`): a captured `mid_v`, a RefreshToken (`DUSKDEAL_711_REFRESH_TOKEN`), or mall credentials used to generate a fresh `mid_v` via AES-GCM exactly like the app's `oa.pb.b(…, true)` path (verified against OPENPOINT 5.76.0: key = first 32 bytes of the mall-key string, zero-padded; IV = first 12 bytes; payload `{"MID_V":"","TimeStamp":"<Taipei now>","MID":…,"GID":…,"VCode":""}`, base64url without padding).

Account/password login cannot mint a LoveFood token: exchange accepts only the encrypted member token, never account/password fields.

### Proxy mode (worker data proxy)

When no login credentials are configured (or they expire), requests go to `{worker}/proxy/711/<endpoint>` for exactly three whitelisted endpoints — `GetNearbyStoreList`, `GetStoreDetail`, `GetStoreByAddress` — via `adapters/proxy_client.py`. The worker injects its own token, returns the upstream JSON unchanged, and never returns a token to the client; the caller sends only the shared proxy key (`X-Duskdeal-Proxy-Key` — env `DUSKDEAL_PROXY_KEY` when present, empty sends no header; else the private proxy-env file (`$DUSKDEAL_PROXY_KEY_FILE`, `~/.config/duskdeal/proxy.env`, or `./proxy.env`); else the bundled default key). The worker URL is likewise a bundled default, so proxy mode works out of the box. A worker 401 surfaces as an error naming `DUSKDEAL_PROXY_KEY`; other proxy failures raise a plain `SevenElevenError` (no further fallback). Self-hosting: [`workers/711-proxy/README.md`](../../workers/711-proxy/README.md).

> [!IMPORTANT]
> **Breaking change (0.4.0):** the worker's former `POST /token` route is retired (404) with no dual-track — upgrade worker and CLI together. An old CLI without local 7-ELEVEN credentials stops working against the upgraded worker. `DUSKDEAL_711_TOKEN_URL` is no longer read; use `DUSKDEAL_711_PROXY_URL` instead (below).

Credential environment variables (also read from `mall.env` for the login-mode ones; real environment wins):

| Variable | Meaning |
|---|---|
| `DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN` | captured `mid_v` (a full URL containing `mid_v=` is also accepted) |
| `DUSKDEAL_711_MALL_KEY` / `DUSKDEAL_711_MID` / `DUSKDEAL_711_GID` | mall credentials (plain `MALL_KEY`/`MID`/`GID` also accepted; mall key falls back to the bundled constant) |
| `DUSKDEAL_711_REFRESH_TOKEN` | previously issued RefreshToken (renewed directly) |
| `DUSKDEAL_711_ACCESS_TOKEN` | still-valid AccessToken JWT |
| `DUSKDEAL_711_LOCAL_SP_KEY` | SharedPreferences decoding key (a bundled default exists) |
| `DUSKDEAL_711_PROXY_URL` | data-proxy worker base URL (bundled default `https://duskdeal-711-proxy.siuwai.workers.dev` in `auth.SEVEN_ELEVEN_PROXY_URL` — proxy works out of the box; env present wins, then mall.env, then the bundled constant. Set to `""` to disable proxy mode / opt out of the relay) |
| `DUSKDEAL_PROXY_KEY` | shared worker caller key (`X-Duskdeal-Proxy-Key`), read by shared `proxy_client.py` (not from `mall.env`): env when present (`""` sends no key header), else private proxy-env file (`$DUSKDEAL_PROXY_KEY_FILE`/`~/.config/duskdeal/proxy.env`/`./proxy.env`), else bundled default key in `proxy_client.py` (public client key); required when the worker sets `PROXY_KEY` |

Also accepted as aliases: `UNIOPEN_MEMBER_TOKEN` (captured `mid_v`), `SEVEN_ELEVEN_REFRESH_TOKEN`, `SEVEN_ELEVEN_ACCESS_TOKEN`. The credentials file itself can be redirected with `$DUSKDEAL_CREDENTIALS_FILE` (loaded before `mall.env`).

Local credential generation needs the optional `cryptography` dependency: `uv tool install "duskdeal-cli[seven-eleven] @ git+https://github.com/siuwai1999/duskdeal-cli"`. Proxy mode does not use it.

## Your own credentials (optional)

With the bundled proxy defaults (worker URL + shared key ship in the CLI; `DUSKDEAL_711_PROXY_URL` / `DUSKDEAL_PROXY_KEY` override them) you can skip setup entirely (proxy mode needs no local credentials) — for download-and-go users with no local credentials, proxy is the effective path. Set up your own credentials to use login mode instead — required if you disable the proxy (`DUSKDEAL_711_PROXY_URL=""`, the relay opt-out; login is retained for users who don't want a third-party relay).

Import MID/GID once — stable per account, stored in a gitignored `mall.env` (`~/.config/duskdeal/mall.env`, or `./mall.env` if it exists; loaded automatically, chmod 600):

| Method | Command | Requirements |
|---|---|---|
| SharedPreferences (no capture) | `duskdeal setup import --from-device` / `--prefs <dir>` | rooted device; decodes stored MID/GID locally with the bundled local-SP key |
| Packet capture | `duskdeal setup import --har <file.har>` | Reqable/mitm with system CA; decrypts a captured `mid_v` (or reads the AccessToken JWT claims) |
| Manual values | `duskdeal setup import --mid <MID> --gid <GID>` | values obtained any legitimate way (e.g. `scripts/frida_dump_mid_gid.js`) |
| Pasted token | `duskdeal setup import --mid-v '<mid_v or URL>'` / `--access-token '<jwt>'` | fresh token from your own app traffic (`mid_v` is single-use per exchange, so capture right before importing) |

> [!WARNING]
> **Web login limitation:** `duskdeal setup login` finds your **GID** (rendered on the account page) but **MID is not exposed on any web page**, so web login alone cannot complete an import. The password is read via `getpass` and never stored.

Check configuration any time (sources/lengths only, never values): `duskdeal setup show`. As an intended retirement change in 0.4.0, its output no longer contains a `credentials.token_broker` entry; live readiness is the `live_ready` flag (login credentials or proxy available). `duskdeal doctor` similarly reports this chain as a `credentials:seven-eleven-tw` check summarizing mode availability.

Refreshing the mall key: it is an app-wide constant bundled with the CLI (StringAdapter ordinal 15 in OPENPOINT 5.76.0's `libapp-core-utils.so`). Maintainers refresh it with `scripts/extract_mall_key.py` (see [`workers/711-proxy/README.md`](../../workers/711-proxy/README.md)); imported MID/GID keep working with a new key.

## Cache (this adapter)

| Data | TTL |
|---|---|
| Freshfoods price index | 24h on disk (only complete fetches persisted) |
| Store address/coordinates (by store number) | 30 days |
| Access token (login mode, local; file mode 600) | until token expiry |

Shared cache mechanics: [../README.md](../README.md#shared-on-disk-cache).
