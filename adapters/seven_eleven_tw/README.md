# 7-ELEVEN Taiwan adapter (i珍食)

Chain id: `seven-eleven-tw`. Live stock only, called directly against
7-ELEVEN's official APIs — never through a third-party proxy, and with
no static catalog fallback: without a live token source, queries fail
with `upstream_error` rather than fabricating stock-free listings.

| File | Contents |
|---|---|
| `auth.py` | Token exchange/refresh/broker flow, `mall.env` loading, prefs decoding, web-login helpers |
| `stock.py` | LoveFood nearby/detail stock queries (`CHAIN`, `DISPLAY_NAME = "7-ELEVEN"`, `DEFAULT_COORDINATES = (25.033, 121.565)` — Taipei City Hall) |
| `catalog.py` | Online store catalog + freshfoods prices, discount windows |

## Live stock

Upstream: `https://lovefood.openpoint.com.tw/LoveFood/api/…`

- Nearby: `Search/FrontendStoreItemStock/GetNearbyStoreList`
- One store: `Search/FrontendStoreItemStock/GetStoreDetail`
- Store address/coords & keyword search:
  `Master/FrontendStore/GetStoreByAddress` (keyword as query param)
- Categories ride along in stock responses (`CategoryStockItems`);
  no separate category fetch is made.

Nearby results carry category summaries (name/qty, **no item list**
upstream); during enrichment (after `filter_zero`/`limit` slicing)
each stocked store is backfilled from `GetStoreDetail` — in parallel,
fail-soft — so products/names/prices are filled in, while
`enrich=False` summaries remain category-only. Search merged near
hits receive the same backfill after merging/slicing; near hits
missing from the nearby list are resolved per store via
`GetStoreDetail` (zero stock → `total_qty: 0`/`live`, failure →
null + warning). `duskdeal store` still
uses `GetStoreDetail` directly. Stock payloads carry no address, coordinates, or
timestamp: address + coordinates are enriched online via
`GetStoreByAddress` (by store number), and `updated_at` is the
Asia/Taipei retrieval time of the live snapshot. (No `phone` field is
emitted for either chain — it is not used.)

## Discount windows (i珍食, Asia/Taipei)

| Time | Rate |
|---|---|
| 10:00–17:00, 20:00–03:00 | 65折 (`0.65`) |
| 19:00–19:59 | 8折 (`0.8`) |
| 17:00–19:00, 03:00–10:00 | no window — `discount_rate` and `discounted_price` are `null` (never guessed) |

See `catalog.current_discount_rate()`. Outside a window, prices are
still shown; only the discounted price is `null`.

## Prices & catalog

- Prices/pictures/codes: `GetStoreDetail` `ItemList` fields
  (`ItemNo`/`Price`/`ItemImageUrl`) are primary for product
  `code`/`price`/`picture_url`. The freshfoods feed
  (`GET https://www.7-11.com.tw/freshfoods/Read_Food_xml_hot.aspx`
  per fresh-food category, matched by normalized-exact product name
  — NFKC-folded, case/whitespace/punctuation-insensitive; a feed
  price is used only when all matches agree on one valid price)
  fills only missing `price`/`picture_url` and never overwrites
  upstream values. `discounted_price = round(final_price *
  discount_rate)` (half-up, current window). The feed-by-name lookup
  has no product code, so `get_product_by_id` is unsupported
  (`None`); stock product codes come from `ItemNo`.
- Stores: `GetStoreByAddress` searched by address/name keyword or store
  number. There is no nationwide listing endpoint, so `list_stores()`
  returns `[]`.
- All catalog functions fail soft (`[]` / `None` / prices left `None`).

## Authentication

LoveFood needs a short-lived AccessToken (~10 min JWT). Tokens are
minted by exchanging an encrypted member token (`mid_v`) at
`POST /LoveFood/api/v1/auth/exchange` (`{"UniopenMemberToken": …}` →
AccessToken + RefreshToken), business calls use
`Authorization: Bearer` (also `?token=`), renewed via
`POST /v1/auth/refresh`; one re-exchange is attempted if refresh fails.

Token sources, in precedence order (first configured wins):

1. `DUSKDEAL_711_ACCESS_TOKEN` — a still-valid AccessToken copied from
   your own app traffic (expiry checked).
2. **Local credentials** (environment or `mall.env`): a captured
   `mid_v`, a RefreshToken (`DUSKDEAL_711_REFRESH_TOKEN`), or mall
   credentials used to generate a fresh `mid_v` via AES-GCM exactly like
   the app's `oa.pb.b(…, true)` path (verified against OPENPOINT
   5.76.0: key = first 32 bytes of the mall-key string, zero-padded;
   IV = first 12 bytes; payload
   `{"MID_V":"","TimeStamp":"<Taipei now>","MID":…,"GID":…,"VCode":""}`,
   base64url without padding).
3. **Token broker** (bundled default, maintainer-hosted): holds the mall
   credentials + RefreshToken server-side, hands out only short-lived
   access tokens. Set `DUSKDEAL_711_TOKEN_URL` to use another broker,
   or `""` to disable the bundled default. Self-hosting:
   [`worker/README.md`](../../worker/README.md).

Account/password login cannot mint a LoveFood token: exchange accepts
only the encrypted member token, never account/password fields.

Credential environment variables (also read from `mall.env`; real
environment wins):

| Variable | Meaning |
|---|---|
| `DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN` | captured `mid_v` (a full URL containing `mid_v=` is also accepted) |
| `DUSKDEAL_711_MALL_KEY` / `DUSKDEAL_711_MID` / `DUSKDEAL_711_GID` | mall credentials (plain `MALL_KEY`/`MID`/`GID` also accepted; mall key falls back to the bundled constant) |
| `DUSKDEAL_711_REFRESH_TOKEN` | previously issued RefreshToken (renewed directly) |
| `DUSKDEAL_711_ACCESS_TOKEN` | still-valid AccessToken JWT |
| `DUSKDEAL_711_LOCAL_SP_KEY` | SharedPreferences decoding key (a bundled default exists) |
| `DUSKDEAL_711_TOKEN_URL` | token broker URL (`""` disables the bundled default) |

Also accepted as aliases: `UNIOPEN_MEMBER_TOKEN` (captured `mid_v`),
`SEVEN_ELEVEN_REFRESH_TOKEN`, `SEVEN_ELEVEN_ACCESS_TOKEN`. The
credentials file itself can be redirected with
`$DUSKDEAL_CREDENTIALS_FILE` (loaded before `mall.env`).

Local credential generation needs the optional `cryptography`
dependency: `uv tool install "duskdeal-cli[seven-eleven] @ git+https://github.com/siuwai1999/duskdeal-cli"`.
The public-broker path never touches it.

## Your own credentials (optional)

With the public broker you can skip setup entirely. To use your own
credentials, import MID/GID once — stable per account, stored in a
gitignored `mall.env` (`~/.config/duskdeal/mall.env`, or `./mall.env`
if it exists; loaded automatically, chmod 600):

| Method | Command | Requirements |
|---|---|---|
| SharedPreferences (no capture) | `duskdeal setup import --from-device` / `--prefs <dir>` | rooted device; decodes stored MID/GID locally with the bundled local-SP key |
| Packet capture | `duskdeal setup import --har <file.har>` | Reqable/mitm with system CA; decrypts a captured `mid_v` (or reads the AccessToken JWT claims) |
| Manual values | `duskdeal setup import --mid <MID> --gid <GID>` | values obtained any legitimate way (e.g. `scripts/frida_dump_mid_gid.js`) |
| Pasted token | `duskdeal setup import --mid-v '<mid_v or URL>'` / `--access-token '<jwt>'` | fresh token from your own app traffic (`mid_v` is single-use per exchange, so capture right before importing) |

> **Web login limitation:** `duskdeal setup login` finds your **GID**
> (rendered on the account page) but **MID is not exposed on any web
> page**, so web login alone cannot complete an import. The password is
> read via `getpass` and never stored.

Check configuration any time (sources/lengths only, never values):
`duskdeal setup show`.

Refreshing the mall key: it is an app-wide constant bundled with the CLI
(StringAdapter ordinal 15 in OPENPOINT 5.76.0's `libapp-core-utils.so`).
Maintainers refresh it with `scripts/extract_mall_key.py` (see
[`worker/README.md`](../../worker/README.md)); imported MID/GID keep
working with a new key.

## Cache (this adapter)

| Data | TTL |
|---|---|
| Freshfoods price index | 24h on disk (only complete fetches persisted) |
| Store address/coordinates (by store number) | 30 days |
| Access token (broker or local; file mode 600) | until token expiry |

Shared cache mechanics: [../README.md](../README.md#shared-on-disk-cache).
