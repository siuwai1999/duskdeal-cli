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
  coordinates) online.  Its ``pkeynew`` id is *not* always the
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
import os
import re
import subprocess
import sys
import time
from typing import Any, Iterable

from adapters import cache as disk_cache
from adapters.base import normalize_name
from adapters.http_client import http_client

SEARCH_URL = "https://app3.family.com.tw/api/familysearch/GetRetailSearchV2"
STORES_URL = "https://family.map.com.tw/famiport/api/dropdownlist/Select_StoreName"
DISCOUNT_RATE = 0.7
_BATCH_SIZE = 50
_STORES_CACHE_TTL = 3600.0  # in-process (within one CLI invocation)
_STORES_DISK_TTL = 24 * 3600.0  # on-disk, across invocations
# Past the TTL but within this grace the stale directory is served
# immediately while a detached refresher updates it for the next run
# (the directory changes slowly; a 12s refresh must not stall a CLI
# invocation once a day).  Beyond the grace, refresh synchronously.
_STORES_STALE_GRACE = 7 * 24 * 3600.0
_STORES_REFRESH_LOCK_TTL = 600.0  # a live refresher holds the lock at most this long
_STORES_CACHE_NAMESPACE = "family-stores"
_ENRICH_TIMEOUT = 5.0  # optional price enrichment deadline (per request/budget)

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
        "chain": "family-mart-tw",
    }


def _disk_stores_with_age() -> tuple[list[dict], float] | None:
    """Directory payload from disk (any age) plus its age in seconds."""
    entry = disk_cache.read_entry("all", _STORES_CACHE_NAMESPACE)
    if entry is None:
        return None
    payload, fetched_at = entry
    if not isinstance(payload, list):
        return None
    stores = [dict(s) for s in payload if isinstance(s, dict)]
    if not stores:
        return None
    return stores, max(0.0, time.time() - fetched_at)


def _disk_stores() -> list[dict] | None:
    """Directory payload from disk (any age), or None."""
    aged = _disk_stores_with_age()
    return aged[0] if aged else None


def _refresh_lock_path():
    return disk_cache.cache_dir() / "family-stores-refresh.lock"


def _refresh_in_flight() -> bool:
    """True when a background refresher recently took the lock."""
    try:
        age = time.time() - _refresh_lock_path().stat().st_mtime
    except OSError:
        return False
    return age < _STORES_REFRESH_LOCK_TTL


def _spawn_background_refresh() -> bool:
    """Spawn the detached directory refresher; True when handled.

    Returns True when a refresher is already running or a new one was
    started — either way the caller should serve the stale directory
    now.  False (spawn failed) tells the caller to refresh
    synchronously instead.  Fail-soft: never raises.
    """
    if _refresh_in_flight():
        return True
    try:
        kwargs: dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "posix":
            kwargs["start_new_session"] = True
        elif hasattr(subprocess, "DETACHED_PROCESS"):  # Windows
            kwargs["creationflags"] = subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
        subprocess.Popen(
            [sys.executable, "-m", "adapters.family_mart_tw.refresh_stores"],
            **kwargs,
        )
        return True
    except Exception:
        return False


def _fetch_all_stores(session: Any = None, *, _force_refresh: bool = False) -> list[dict]:
    global _stores_cache
    now = time.monotonic()
    if _stores_cache is not None and now - _stores_cache[0] < _STORES_CACHE_TTL:
        return _stores_cache[1]
    fresh = disk_cache.read_fresh(
        "all", _STORES_CACHE_NAMESPACE, ttl=_STORES_DISK_TTL
    )
    if isinstance(fresh, list) and fresh:
        stores = [dict(s) for s in fresh if isinstance(s, dict)]
        if stores:
            _stores_cache = (now, stores)
            return stores
    if not _force_refresh:
        # Stale-while-revalidate: serve the stale directory instantly
        # and let a detached refresher update it for the next run,
        # within the grace window.  Beyond grace (or if spawning
        # fails) fall through to the synchronous refresh below.
        aged = _disk_stores_with_age()
        if aged is not None:
            stale_stores, age = aged
            if age <= _STORES_STALE_GRACE and _spawn_background_refresh():
                return stale_stores
    http = http_client(session)
    try:
        response = http.post(STORES_URL, json={"store": ""}, headers=_HEADERS, timeout=30)
        response.raise_for_status()
        data = response.json()
    except Exception:
        # Refresh failed: fall back to the stale on-disk directory
        # rather than returning nothing for an otherwise-known store.
        return _disk_stores() or []
    if not isinstance(data, list):
        return _disk_stores() or []
    stores = [_normalize_store(raw) for raw in data if isinstance(raw, dict)]
    if stores:
        _stores_cache = (now, stores)
        disk_cache.write_entry("all", _STORES_CACHE_NAMESPACE, stores)
        return stores
    return _disk_stores() or []


def list_stores(session: Any = None) -> list[dict]:
    # Copies: callers (search merging) mutate the dicts they get.
    return [dict(store) for store in _fetch_all_stores(session)]


def search_stores(keyword: str, session: Any = None) -> list[dict]:
    if not keyword:
        return []
    needle = normalize_name(keyword)
    return [
        dict(store)
        for store in _fetch_all_stores(session)
        if needle in normalize_name(store.get("name") or "")
        or needle in normalize_name(store.get("address") or "")
    ]


def get_store(store_id: str, session: Any = None) -> dict | None:
    if not store_id:
        return None
    for store in _fetch_all_stores(session):
        if store["store_id"] == store_id:
            return dict(store)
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


def _search_items(keyword: str, session: Any = None, timeout: float = 20) -> list[dict]:
    http = http_client(session)
    try:
        response = http.get(
            SEARCH_URL,
            params={"keyword": keyword, "languageCode": "zh-TW"},
            headers=_HEADERS,
            timeout=timeout,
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


def _items_by_code(
    codes: Iterable[str], session: Any = None, timeout: float = 20
) -> dict[str, dict]:
    """Map CMNO -> chosen search item, via batched product-<id> queries."""
    wanted = {str(c) for c in codes if c not in (None, "")}
    found: dict[str, list[dict]] = {}
    ordered = sorted(wanted)
    for start in range(0, len(ordered), _BATCH_SIZE):
        batch = ordered[start : start + _BATCH_SIZE]
        keyword = ",".join("product-" + code for code in batch)
        for item in _search_items(keyword, session, timeout=timeout):
            item_id = str(item.get("id") or "").removeprefix("product-")
            if item_id in wanted:
                found.setdefault(item_id, []).append(item)
    result: dict[str, dict] = {}
    for code, items in found.items():
        chosen = _unique_price_item(items)
        if chosen is not None:
            result[code] = chosen
    return result


def _item_by_name(
    name: str, session: Any = None, timeout: float = 20
) -> dict | None:
    if not name:
        return None
    # Search without the 配貨 prefix; match exactly after cleaning.
    query = re.sub(r"^(?:星[—－-]?)?[一二三四五六日]配", "", name.strip())
    items = _search_items(query or name, session, timeout=timeout)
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


def enrich_products(
    products: list[dict], session: Any = None, timeout: float = _ENRICH_TIMEOUT
) -> None:
    """Fill price/discounted_price/picture_url on stock product dicts in place.

    Price filling is optional enrichment: it runs under a short
    ``timeout`` budget (default 5s total for the name-fallback phase);
    once the budget is spent, remaining products keep ``None`` prices
    instead of stalling the whole command on a slow upstream.
    """
    started = time.monotonic()

    def remaining() -> float:
        return timeout - (time.monotonic() - started)

    by_code: dict[str, dict] = {}
    if remaining() > 0:
        by_code = _items_by_code(
            [p.get("code") for p in products], session, timeout=remaining()
        )
    by_name: dict[str, dict | None] = {}
    for product in products:
        item = by_code.get(str(product.get("code") or ""))
        if item is None:
            name = product.get("name") or ""
            if name not in by_name:
                budget = remaining()
                if budget <= 0:
                    by_name[name] = None
                else:
                    try:
                        by_name[name] = _item_by_name(name, session, timeout=budget)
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
