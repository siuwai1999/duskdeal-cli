# FamilyMart Taiwan adapter (友善食光)

Chain id: `family-mart-tw`. Live stock, no authentication. Prices and the store directory are fetched online from FamilyMart's official APIs at query time — no static catalog.

| File | Contents |
|---|---|
| `stock.py` | 友善食光 live stock (`CHAIN`, `DISPLAY_NAME = "FamilyMart"`, `REQUIRES_COORDINATES = True`, `DISCOUNT_RATE = 0.7`) |
| `catalog.py` | Online store directory + retail-search prices |
| `refresh_stores.py` | Detached background refresher for the store-directory cache |

## Live stock

- `POST https://stamp.family.com.tw/api/maps/MapProductInfo` with fixed `ProjectCode: "202106302"` and coordinates. No login/token needed. Upstream stock syncs roughly every 30 minutes. (Uses `requests`: stdlib `urllib` gets its connection dropped by this endpoint in some environments.) `nearby` lists only stores with discounted stock.
- The upstream API queries by coordinates only, so `store` requires `--lat/--lng` near the store — unless coordinates can be resolved from the catalog directory first (see `adapters/base.py`).
- A sold-out store queried via `store` returns `total_qty: 0`, not `store_not_found`; only a store absent from the catalog is not found.

## Discount

友善食光 near-expiry items are released from 17:00, and any near-expiry item the APIs surface is 7折 — no time-based branching: `discount_rate: 0.7` on every returned product.

## Prices & catalog

- **Prices:** `GET https://app3.family.com.tw/api/familysearch/GetRetailSearchV2` with `keyword=product-<CMNO>` batched (50/call); `discounted_price = round(price * 0.7)` (half-up). Id misses fall back to a name search, matched exactly after stripping the 配貨 prefix and normalizing. Conflicting prices are omitted (`price: null`), never guessed.
- **Stores:** `POST https://family.map.com.tw/famiport/api/dropdownlist/Select_StoreName` with `{"store": ""}` returns the nationwide directory (name/address/coordinates) online.
- **Two store ids:** the directory's `pkeynew` is not always the stock API's `oldPKey`, but the emitted `store_id` is canonical `pkeynew` on every path (search far/merged/zero-stock, `store`, `nearby`) whenever the pairing is known or resolvable — the same store carries one id everywhere, safe as a dedup/cache key. Pairings resolve by directory name on the `store`/`nearby` paths even when the id map cannot persist (`--no-cache`); the stock id survives only as a fallback when the directory has no same-name entry. No extra field is emitted, so the JSON shape stays identical to the other chains. `store` accepts either id (`pkeynew` is resolved back via the catalog entry's coordinates/name); identity mappings learned while a store has stock are cached 30 days, so a sold-out store can still be found by bare `oldPKey`.
- All catalog functions fail soft (`[]` / `None` / prices left `None`).

## Cache (this adapter)

| Data | TTL |
|---|---|
| Nationwide store directory | 24h, then serve-stale + detached background refresh (`refresh_stores.py`); synchronous refresh past a 7-day grace, stale fallback on failure |
| `oldPKey` ↔ `pkeynew` identity map | 30 days |

Shared cache mechanics: [../README.md](../README.md#shared-on-disk-cache).
