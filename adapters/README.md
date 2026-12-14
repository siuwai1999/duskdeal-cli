# Adapters

Each convenience-store chain is one self-contained subpackage of `adapters/`:
chain-specific details (auth, discounts, prices, caches, API notes) live in
each folder's own `README.md`, and adding a chain needs no edits elsewhere.

```text
adapters/
├── __init__.py
├── base.py       # AdapterError + Adapter descriptor contract (modes below)
├── registry.py   # auto-discovers adapters/*/stock.py by chain id
├── cache.py      # shared on-disk cache (see below)
├── http_client.py
├── proxy_client.py   # shared worker data-proxy transport (proxy key env)
├── seven_eleven_tw/   # see seven_eleven_tw/README.md
├── family_mart_tw/    # see family_mart_tw/README.md
└── pxmart_tw/         # see pxmart_tw/README.md
```

## Overview

`cli/` and `catalog/` dispatch stock/catalog through `adapters.registry`;
`setup`/`doctor` are likewise generic:

- **Setup** routes by `--chain` to an optional `setup.py` hook (the default
  chain, 7-ELEVEN, keeps its historical flow when it has no hook).
- **Doctor** asks each adapter's optional `credential_status()` hook.

## Layout of one adapter

| File | Required? | Contents |
|---|---|---|
| `stock.py` | yes | Live stock queries against the chain's official API |
| `catalog.py` | optional | Online store catalog + product price lookups (same folder, official APIs) |
| `README.md` | yes | This chain's auth, discounts, prices, caches, API notes |

> [!NOTE]
> There is no static/pre-generated catalog anywhere: catalog lookups call the
> chain's official upstream APIs at query time. Do not add data files.

## Contract (`adapters/base.py`)

Required in `stock.py`:

- `nearby_stock(latitude, longitude, limit=None, enrich=True)` — `limit`
  slices nearest-first before enrichment; `enrich=False` skips optional
  address/price enrichment (bare summaries for cross-chain merge-then-enrich
  flows).
- `store_stock(store_id, latitude, longitude) -> dict | None`
- An error class subclassing `adapters.base.AdapterError`, so the CLI can
  catch upstream failures without knowing each chain's type.

### Optional stock attributes/hooks

- `CHAIN` (default: folder name with `_` → `-`, e.g. `family_mart_tw` →
  `family-mart-tw`), `DISPLAY_NAME`
- `REQUIRES_COORDINATES` / `DEFAULT_COORDINATES` — store lookup without
  coordinates: error, or fall back to a default point.
- `search_stores(keyword, latitude, longitude, limit=None)` — non-default
  keyword search; return `SearchResults` (or `(stores, warnings)`) to surface
  partial failures as warnings.
- `enrich_stores(stores, latitude, longitude)` — fill address/price fields on
  fetched summaries in place (second phase of two-stage nearby).
- `nearby_with_warnings(lat, lng)` / `store_with_warnings(store_id, lat, lng)`
  — encapsulate chain-specific policy, returning `(result, warnings)`.
- `has_login_credentials()` / `proxy_available()` — optional predicates the
  resolver consults before trying login/proxy (absent = assumed available).
- `credential_status()` — optional status hook for `doctor` (absent = doctor
  skips the adapter's offline check).

### Auth modes (`MODE_HANDLERS`)

`MODE_HANDLERS` — `{mode: {"nearby": fn, "store": fn, "search": fn|None}}`
declares how each mode serves each operation (signatures match
`nearby_stock` / `store_stock` / `search_stores`). Modes are tried in fixed
order `MODE_ORDER = (direct, login, proxy)` by
`Adapter.nearby/store_detail/search_with_warnings`; only
`AuthMissingError` / `AuthExpiredError` (from `adapters.base`) fall through to
the next mode — any other error stops and keeps the existing error/warning
behavior. Absent `MODE_HANDLERS` = legacy single direct mode composed from
the hooks above, so old adapters and test fakes keep working unchanged.

Current declarations: FamilyMart direct-only; 7-ELEVEN and PX Mart login +
proxy.

### Proxy transport & keys

In proxy mode the stock module calls the worker via `adapters/proxy_client.py`
(`proxy_get_json` / `proxy_post_json`), which sends the shared key as
`X-Duskdeal-Proxy-Key`. Key source, in precedence order:

1. Env `DUSKDEAL_PROXY_KEY` when present (empty → no key header, opt-out).
2. Else the private proxy-env file (`~/.config/duskdeal/proxy.env`,
   `$DUSKDEAL_PROXY_KEY_FILE`, or `./proxy.env`, mirroring the per-chain
   token files).
3. Else the bundled default key in `proxy_client.py` — a public client key;
   abuse control is the worker rate limiter, rotation requires a CLI
   release.

Failures raise `AdapterError` (a worker 401 names `DUSKDEAL_PROXY_KEY`).

> [!NOTE]
> The worker holds the upstream credentials and returns upstream JSON
> unchanged; no client token is ever sent.

Per-chain proxy URLs are bundled by default so proxy mode works out of the
box (for download-and-go users with no local credentials login is unavailable,
so proxy is the effective path; login is retained for users who opt out of
the relay):

| Env var | Precedence |
|---|---|
| `DUSKDEAL_711_PROXY_URL` (7-ELEVEN) | Env present — even empty, which disables — wins, then mall.env, then the bundled `https://duskdeal-711-proxy.siuwai.workers.dev` |
| `DUSKDEAL_PXMART_PROXY_URL` (PX Mart) | Env present — even empty, which disables — wins, else the bundled `https://duskdeal-pxmart-proxy.siuwai.workers.dev` |

### Catalog contract (optional)

`catalog.py`, all fail-soft (`[]` / `None` on upstream failure):

- `list_stores()`, `search_stores(keyword)`, `get_store(store_id)`
- `lookup_product(name)`, `get_product_by_id(product_id)`
- `enrich_products(products, session=None)` — fill `price` /
  `discounted_price` / `picture_url` on stock products in place via direct
  upstream lookups.
- `format_catalog_product(raw)` — raw upstream item → output shape.

## Setup hook contract (`adapters/<name>/setup.py`, optional)

`duskdeal setup --chain <id> <command>` (default chain `seven-eleven-tw`)
loads `adapters/<chain>/setup.py` when present and calls
`run_setup(command, args)`. Return-value contract is **bool | int** (enforced
by `cli/setup_cmd.py:_hook_exit_code`):

| Return | Meaning |
|---|---|
| `False` or `None` | Not handled; the dispatcher may fall through (default chain only, to its historical `import`/`login`/`show` implementations) or report `unsupported_command` |
| `True` | Handled, exit code 0 (success only) |
| any `int` | Handled, and that int is the process exit code |

> [!IMPORTANT]
> A hook that handled a command but failed MUST return a nonzero int, never
> `False` — `False` is reserved exclusively for "not handled", and a bool
> alone cannot express handled-but-failed. (PX Mart's hook forwards
> `auth.run_login`'s exit code verbatim for exactly this reason; its
> `show`/`import` commands return `False` → `unsupported_command`, exit 2.)

Chains without a setup module are an error for non-default chains, never a
silent fall-back to 7-ELEVEN.

## Doctor credential checks

`duskdeal doctor` emits one `credentials:<chain>` check per adapter that
defines a `credential_status()` hook (currently only
`credentials:seven-eleven-tw`); the detail summarizes mode availability
(`direct: …, login: …, proxy: …`) plus the hook's own detail text. Adapters
without the hook are skipped offline (`--live` still probes them).

> [!NOTE]
> `duskdeal setup show` (7-ELEVEN) no longer reports
> `credentials.token_broker` — that source was retired with the worker token
> route in 0.4.0 (intended change).

## Shared on-disk cache

The CLI is a new process per invocation, so `adapters/cache.py` persists
slow-changing payloads under `~/.cache/duskdeal/` (override with
`DUSKDEAL_CACHE_DIR`; `$XDG_CACHE_HOME` honoured). Writes are atomic and
fail-soft; `private=True` entries (access tokens) are mode `0o600`. Disabled
by `--no-cache` or `DUSKDEAL_NO_CACHE=1`. Stock quantities are never cached.
Per-chain entries and TTLs are documented in each adapter's README;
geocoding results (`cli/geocode.py`) are cached 90 days.

## Adding a new chain

1. Create `adapters/<name>/stock.py` implementing the required contract
   above, declaring `MODE_HANDLERS` when the chain needs more than direct
   mode (see an existing adapter for a worked example).
2. Optionally add `adapters/<name>/catalog.py` for online catalog/prices, and
   `adapters/<name>/setup.py` (+ `credential_status()` in `stock.py`) when
   the chain needs credential setup/status.
3. Add `adapters/<name>/README.md` documenting the chain.

The new chain immediately appears in `--chain` choices for `nearby` / `store`
/ `search` and in `catalog` lookups, with no changes to `cli/` or `catalog/`.
