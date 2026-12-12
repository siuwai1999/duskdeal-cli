"""Online catalog + price lookups for FamilyMart Taiwan (direct upstream).

Everything here calls FamilyMart's official APIs at query time; there
is no static/pre-generated catalog involved:

- Prices: ``GET https://app3.family.com.tw/api/familysearch/GetRetailSearchV2``
  with ``keyword=product-<CMNO>`` (comma-batched, 50 per call), the
  same direct lookup Friendly-Cat's generator
  (``family_products.py``) uses to build its JSON.  Names that miss
  by id fall back to a name search, matched exactly after stripping
  the 配貨 prefix (``二配`` etc.) and normalizing.  A price is only
  reported when every matched candidate agrees on one valid price --
  conflicting prices are omitted rather than guessed.
- Stores: ``POST https://family.map.com.tw/famiport/api/dropdownlist/Select_StoreName``
  with ``{"store": ""}`` returns the full store list (name/address/
  phone/coordinates) online.  Its ``pkeynew`` id is *not* always the
  ``oldPKey`` used by the stock API, so catalog store ids are only
  guaranteed stable within this catalog.

All functions fail soft (``[]`` / ``None`` / prices left as ``None``)
when the upstream is unreachable.

友善食光 near-expiry items are released from 17:00, and any
near-expiry item the APIs surface is 7折 — there is no time-based
branching for this chain, so ``DISCOUNT_RATE`` below is a constant
0.7 for every product it returns.
"""

from __future__ import annotations

import math
import re
import time
from typing import Any, Iterable

import requests

from adapters.base import normalize_name

SEARCH_URL = "https://app3.family.com.tw/api/familysearch/GetRetailSearchV2"
STORES_URL = "https://family.map.com.tw/famiport/api/dropdownlist/Select_StoreName"
DISCOUNT_RATE = 0.7
_BATCH_SIZE = 50
_STORES_CACHE_TTL = 3600.0

_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
}

_stores_cache: tuple[float, list[dict]] | None = None


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------


def _normalize_store(raw: dict) -> dict:
    def _float(value: Any) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    return {
        "store_id": str(raw.get("pkeynew") or ""),
        "name": raw.get("Name") or raw.get("name"),
        "address": raw.get("addr") or raw.get("address"),
        "latitude": _float(raw.get("py_wgs84") or raw.get("latitude")),
        "longitude": _float(raw.get("px_wgs84") or raw.get("longitude")),
        "phone": raw.get("Tel") or raw.get("phone"),
        "chain": "family-mart-tw",
    }


def _fetch_all_stores(session: Any = None) -> list[dict]:
    global _stores_cache
    now = time.monotonic()
    if _stores_cache is not None and now - _stores_cache[0] < _STORES_CACHE_TTL:
        return _stores_cache[1]
    http = session or requests
    try:
        response = http.post(STORES_URL, json={"store": ""}, headers=_HEADERS, timeout=30)
        response.raise_for_status()
        data = response.json()
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    stores = [_normalize_store(raw) for raw in data if isinstance(raw, dict)]
    if stores:
        _stores_cache = (now, stores)
    return stores


def list_stores(session: Any = None) -> list[dict]:
    return list(_fetch_all_stores(session))


def search_stores(keyword: str, session: Any = None) -> list[dict]:
    if not keyword:
        return []
    needle = normalize_name(keyword)
    return [
        store
        for store in _fetch_all_stores(session)
        if needle in normalize_name(store.get("name") or "")
        or needle in normalize_name(store.get("address") or "")
    ]


def get_store(store_id: str, session: Any = None) -> dict | None:
    if not store_id:
        return None
    for store in _fetch_all_stores(session):
        if store["store_id"] == store_id:
            return store
    return None


# ---------------------------------------------------------------------------
# Product prices (direct retail-search API)
# ---------------------------------------------------------------------------


def _valid_price(item: dict) -> int | float | None:
    raw = item.get("price")
    if isinstance(raw, bool):
        return None
    try:
        price = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None
    return int(price) if price.is_integer() else price


def _clean_name(name: str) -> str:
    """Strip the 配貨 prefix (二配/星一配…) then normalize for matching."""
    cleaned = re.sub(r"^(?:星[—－-]?)?[一二三四五六日]配", "", name or "")
    return normalize_name(cleaned)


def _search_items(keyword: str, session: Any = None) -> list[dict]:
    http = session or requests
    try:
        response = http.get(
            SEARCH_URL,
            params={"keyword": keyword, "languageCode": "zh-TW"},
            headers=_HEADERS,
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return []
    if not isinstance(payload, dict) or payload.get("isSuccess") is not True:
        return []
    result = payload.get("result")
    if not isinstance(result, dict):
        return []
    info = result.get("storeInfo")
    if not isinstance(info, dict):
        return []
    products = info.get("product")
    if not isinstance(products, list):
        return []
    return [p for p in products if isinstance(p, dict)]


def _unique_price_item(items: list[dict]) -> dict | None:
    """The single item to take a price from, or None if prices conflict/miss."""
    valid = [item for item in items if _valid_price(item) is not None]
    prices = {_valid_price(item) for item in valid}
    if len(prices) != 1:
        return None
    return valid[0]


def format_catalog_product(product: dict) -> dict:
    """Format a raw retail-search item for output."""
    return {
        "id": str(product.get("id") or "").removeprefix("product-") or None,
        "name": product.get("name") or product.get("title"),
        "price": _valid_price(product),
        "picture_url": product.get("image") or product.get("picture_url"),
    }


def _items_by_code(codes: Iterable[str], session: Any = None) -> dict[str, dict]:
    """Map CMNO -> chosen search item, via batched product-<id> queries."""
    wanted = {str(c) for c in codes if c not in (None, "")}
    found: dict[str, list[dict]] = {}
    ordered = sorted(wanted)
    for start in range(0, len(ordered), _BATCH_SIZE):
        batch = ordered[start : start + _BATCH_SIZE]
        keyword = ",".join("product-" + code for code in batch)
        for item in _search_items(keyword, session):
            item_id = str(item.get("id") or "").removeprefix("product-")
            if item_id in wanted:
                found.setdefault(item_id, []).append(item)
    result: dict[str, dict] = {}
    for code, items in found.items():
        chosen = _unique_price_item(items)
        if chosen is not None:
            result[code] = chosen
    return result


def _item_by_name(name: str, session: Any = None) -> dict | None:
    if not name:
        return None
    # Search without the 配貨 prefix; match exactly after cleaning.
    query = re.sub(r"^(?:星[—－-]?)?[一二三四五六日]配", "", name.strip())
    items = _search_items(query or name, session)
    matches = [
        item
        for item in items
        if isinstance(item.get("name"), str) and _clean_name(item["name"]) == _clean_name(name)
    ]
    return _unique_price_item(matches)


def lookup_product(name: str, session: Any = None) -> dict | None:
    item = _item_by_name(name, session)
    return format_catalog_product(item) if item is not None else None


def get_product_by_id(product_id: str, session: Any = None) -> dict | None:
    if not product_id:
        return None
    items = _items_by_code([product_id], session)
    item = items.get(str(product_id))
    return format_catalog_product(item) if item is not None else None


def _discounted(price: int | float) -> int:
    # Match Friendly-Cat's Math.round(price * 0.7) (half-up, not banker's).
    return math.floor(price * DISCOUNT_RATE + 0.5)


def enrich_products(products: list[dict], session: Any = None) -> None:
    """Fill price/discounted_price/picture_url on stock product dicts in place."""
    by_code = _items_by_code([p.get("code") for p in products], session)
    by_name: dict[str, dict | None] = {}
    for product in products:
        item = by_code.get(str(product.get("code") or ""))
        if item is None:
            name = product.get("name") or ""
            if name not in by_name:
                try:
                    by_name[name] = _item_by_name(name, session)
                except Exception:
                    by_name[name] = None
            item = by_name[name]
        if item is None:
            product["price"] = None
            product["discounted_price"] = None
            product["picture_url"] = None
            continue
        price = _valid_price(item)
        product["price"] = price
        product["discounted_price"] = _discounted(price) if price is not None else None
        product["picture_url"] = item.get("image") or item.get("picture_url")
