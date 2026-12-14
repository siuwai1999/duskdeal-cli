# Adapters

Each convenience-store chain is one subpackage of `adapters/`:

```text
adapters/
├── base.py       # AdapterError + Adapter descriptor contract
├── registry.py   # auto-discovers adapters/*/stock.py by chain id
├── cache.py      # shared on-disk cache (see below)
├── http_client.py
├── seven_eleven_tw/   # see seven_eleven_tw/README.md
├── family_mart_tw/    # see family_mart_tw/README.md
└── pxmart_tw/         # see pxmart_tw/README.md
```

`cli/` and `catalog/` dispatch stock/catalog through
`adapters.registry` (the 7-ELEVEN-specific `setup`/`doctor` credential
checks aside), so a chain is fully self-contained in its folder —
adding one needs no edits elsewhere.
Chain-specific details live in each folder's own `README.md`.

## Layout of one adapter

| File | Required? | Contents |
|---|---|---|
| `stock.py` | yes | Live stock queries against the chain's official API |
| `catalog.py` | optional | Online store catalog + product price lookups (same folder, official APIs) |
| `README.md` | yes | This chain's auth, discounts, prices, caches, API notes |

There is no static/pre-generated catalog anywhere: catalog lookups call
the chain's official upstream APIs at query time. Do not add data files.

## Contract (`adapters/base.py`)

Required in `stock.py`:

- `nearby_stock(latitude, longitude, limit=None, enrich=True)` —
  `limit` slices nearest-first before enrichment; `enrich=False` skips
  optional address/price enrichment (bare summaries for cross-chain
  merge-then-enrich flows).
- `store_stock(store_id, latitude, longitude) -> dict | None`
- An error class subclassing `adapters.base.AdapterError`, so the CLI
  can catch upstream failures without knowing each chain's type.

Optional stock attributes/hooks:

- `CHAIN` (default: folder name with `_` → `-`, e.g. `family_mart_tw` →
  `family-mart-tw`), `DISPLAY_NAME`
- `REQUIRES_COORDINATES` / `DEFAULT_COORDINATES` — store lookup without
  coordinates: error, or fall back to a default point.
- `search_stores(keyword, latitude, longitude, limit=None)` —
  non-default keyword search; return `SearchResults` (or
  `(stores, warnings)`) to surface partial failures as warnings.
- `enrich_stores(stores, latitude, longitude)` — fill address/price
  fields on fetched summaries in place (second phase of two-stage nearby).
- `nearby_with_warnings(lat, lng)` / `store_with_warnings(store_id, lat, lng)` —
  encapsulate chain-specific policy, returning `(result, warnings)`.

Optional catalog contract (`catalog.py`), all fail-soft
(`[]` / `None` on upstream failure):

- `list_stores()`, `search_stores(keyword)`, `get_store(store_id)`
- `lookup_product(name)`, `get_product_by_id(product_id)`
- `enrich_products(products, session=None)` — fill `price` /
  `discounted_price` / `picture_url` on stock products in place via
  direct upstream lookups.
- `format_catalog_product(raw)` — raw upstream item → output shape.

## Shared on-disk cache

The CLI is a new process per invocation, so `adapters/cache.py` persists
slow-changing payloads under `~/.cache/duskdeal/` (override with
`DUSKDEAL_CACHE_DIR`; `$XDG_CACHE_HOME` honoured). Writes are atomic and
fail-soft; `private=True` entries (access tokens) are mode `0o600`.
Disabled by `--no-cache` or `DUSKDEAL_NO_CACHE=1`. Stock quantities are
never cached. Per-chain entries and TTLs are documented in each adapter's
README; geocoding results (`cli/geocode.py`) are cached 90 days.

## Adding a new chain

1. Create `adapters/<name>/stock.py` implementing the required contract
   above (see an existing adapter for a worked example).
2. Optionally add `adapters/<name>/catalog.py` for online catalog/prices.
3. Add `adapters/<name>/README.md` documenting the chain.

The new chain immediately appears in `--chain` choices for
`nearby` / `store` / `search` and in `catalog` lookups, with no changes
to `cli/` or `catalog/`.
