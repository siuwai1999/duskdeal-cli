"""Online catalog + price lookups for 7-ELEVEN Taiwan (direct upstream).

Everything here calls 7-ELEVEN's official APIs at query time; there
is no static/pre-generated catalog involved:

- Prices: ``GET https://www.7-11.com.tw/freshfoods/Read_Food_xml_hot.aspx``
  per fresh-food category (the same official feed Friendly-Cat's
  crawler snapshots into its JSON).  Items are matched by exact name
  (then normalized-exact); a price is only reported when all matches
  agree on one valid price.  The XML carries no product code, so
  ``get_product_by_id`` is unsupported (``None``).
- Stores: the LoveFood ``Master/FrontendStore/GetStoreByAddress``
  API (keyword as query param, token from ``stock``'s auth flow),
  searched by address/name keyword or by store number.  There is no
  nationwide listing endpoint exposed this way, so ``list_stores``
  returns ``[]``.

All functions fail soft (``[]`` / ``None`` / prices left as ``None``)
when the upstream is unreachable.

i珍食 discounts are time-based (Asia/Taipei): 65折 10:00-17:00 and
20:00-03:00, 8折 19:00-19:59, and no discount window 17:00-19:00 /
03:00-10:00.  See :func:`current_discount_rate`.
"""

from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from adapters import cache as disk_cache
from adapters.base import normalize_name
from adapters.http_client import http_client

FRESHFOODS_URL = "https://www.7-11.com.tw/freshfoods/Read_Food_xml_hot.aspx"
# Category folders in the same order the official feed's index
# parameter expects (also used to build picture URLs).
CATEGORIES = [
    "19_star", "1_Ricerolls", "16_sandwich", "2_Light", "3_Cuisine",
    "4_Snacks", "5_ForeignDishes", "6_Noodles", "7_Oden", "8_Bigbite",
    "9_Icecream", "10_Slurpee", "11_bread", "hot", "12_steam",
    "13_luwei", "15_health", "17_ohlala", "18_veg", "20_panini",
    "21_ice", "22_ice",
]
_PRICE_INDEX_TTL = 3600.0  # in-process (within one CLI invocation)
_PRICE_DISK_TTL = 24 * 3600.0  # on-disk, across invocations
_PRICE_DISK_NAMESPACE = "seven-price-index"
# Price filling is optional enrichment; a slow category feed must not
# stall a stock query (the fetches run in parallel, so this bounds the
# whole index load at ~5s).
_PRICE_FETCH_TIMEOUT = 5.0
TAIPEI = ZoneInfo("Asia/Taipei")

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/114.0.0.0 Safari/537.36",
    "Accept": "text/xml, application/xml, */*",
}

# normalized-name -> entry | None (None = conflicting prices, omit)
_price_index_cache: tuple[float, dict[str, dict | None]] | None = None


# ---------------------------------------------------------------------------
# Stores (via stock's authenticated LoveFood client)
# ---------------------------------------------------------------------------


def _stores_by_keyword(keyword: str, session: Any = None) -> list[dict]:
    # Imported lazily: stock imports nothing from catalog at module
    # level (keeps the dependency one-way), and the token flow lives
    # in stock/auth.
    from adapters.seven_eleven_tw import stock

    return stock.stores_by_keyword(keyword, session=session)


def list_stores(session: Any = None) -> list[dict]:
    # GetStoreByAddress requires a keyword; no nationwide listing.
    return []


def search_stores(keyword: str, session: Any = None) -> list[dict]:
    if not keyword:
        return []
    try:
        return _stores_by_keyword(keyword, session)
    except Exception:
        return []


def get_store(store_id: str, session: Any = None) -> dict | None:
    if not store_id:
        return None
    # By-store-number lookups hit the 30-day disk cache in stock first
    # (address/coords for a known store number barely change).
    try:
        from adapters.seven_eleven_tw import stock

        # A None here means the live by-number search already ran and
        # found no match; only an exception falls through to the
        # keyword search below.
        return stock.cached_store_by_id(str(store_id), http_client(session))
    except Exception:
        pass
    try:
        stores = _stores_by_keyword(str(store_id), session)
    except Exception:
        return None
    for store in stores:
        if store["store_id"] == str(store_id):
            return store
    return None


# ---------------------------------------------------------------------------
# Product prices (official freshfoods XML feed)
# ---------------------------------------------------------------------------


def _valid_price(raw: Any) -> int | None:
    try:
        price = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None
    return int(price) if price.is_integer() else price  # type: ignore[return-value]


def _load_price_index(session: Any = None) -> dict[str, dict | None]:
    """normalized name -> {name, price, picture_url} (None = price conflict)."""
    global _price_index_cache
    now = time.monotonic()
    if _price_index_cache is not None and now - _price_index_cache[0] < _PRICE_INDEX_TTL:
        return _price_index_cache[1]

    disk = disk_cache.read_fresh(
        "all", _PRICE_DISK_NAMESPACE, ttl=_PRICE_DISK_TTL
    )
    if isinstance(disk, dict) and disk:
        _price_index_cache = (now, disk)
        return disk

    http = http_client(session)

    def fetch_category(idx_folder):
        idx, folder = idx_folder
        try:
            response = http.get(
                FRESHFOODS_URL,
                params={"": idx},
                headers=_HEADERS,
                timeout=_PRICE_FETCH_TIMEOUT,
            )
            response.raise_for_status()
            return folder, ElementTree.fromstring(response.content)
        except Exception:
            return folder, None

    # Categories are independent feeds; fetch concurrently, then
    # merge in category order so conflict detection is deterministic.
    with ThreadPoolExecutor(max_workers=len(CATEGORIES)) as pool:
        fetched = list(pool.map(fetch_category, enumerate(CATEGORIES)))

    index: dict[str, dict | None] = {}
    successes = 0
    for folder, root in fetched:
        if root is None:
            continue
        successes += 1
        for item in root.findall(".//Item"):
            name = item.findtext("name") or ""
            price = _valid_price(item.findtext("price"))
            if not name or price is None:
                continue
            image = item.findtext("image") or ""
            entry = {
                "name": name,
                "price": price,
                "picture_url": (
                    f"https://www.7-11.com.tw/freshfoods/{folder}/{image}"
                    if image
                    else None
                ),
            }
            key = normalize_name(name)
            existing = index.get(key, entry)
            if existing is not None and existing["price"] != price:
                index[key] = None  # conflicting prices: never guess
            else:
                index[key] = existing
    if successes:
        _price_index_cache = (now, index)
        # Only a complete fetch is persisted for 24h: a partial index
        # cached that long would hide prices for the missing categories.
        if successes == len(CATEGORIES):
            disk_cache.write_entry("all", _PRICE_DISK_NAMESPACE, index)
        return index
    # Every category failed: fall back to a stale on-disk index if any.
    stale = disk_cache.read_entry("all", _PRICE_DISK_NAMESPACE)
    if stale is not None and isinstance(stale[0], dict) and stale[0]:
        _price_index_cache = (now, stale[0])
        return stale[0]
    return index


def format_catalog_product(product: dict) -> dict:
    """Format a raw price-index entry for output."""
    return {
        "id": None,
        "name": product.get("name"),
        "price": product.get("price"),
        "picture_url": product.get("picture_url"),
    }


def _entry_for_name(name: str, session: Any = None) -> dict | None:
    if not name:
        return None
    return _load_price_index(session).get(normalize_name(name))


def lookup_product(name: str, session: Any = None) -> dict | None:
    entry = _entry_for_name(name, session)
    return format_catalog_product(entry) if entry is not None else None


def get_product_by_id(product_id: str, session: Any = None) -> dict | None:
    # The freshfoods XML feed carries no product codes/ids.
    return None


def current_discount_rate(now: datetime | None = None) -> float | None:
    """Current i珍食 discount rate by Taipei time, or None outside windows.

    Windows (daily): 10:00-17:00 → 0.65, 19:00-19:59 → 0.8,
    20:00-03:00 → 0.65.  17:00-19:00 and 03:00-10:00 have no i珍食
    window, so the rate (and any discounted price) is ``None``
    rather than a guessed default.  Naive datetimes are treated as
    Taipei wall time; aware ones are converted.
    """
    if now is None:
        moment = datetime.now(TAIPEI)
    elif now.tzinfo is None:
        moment = now.replace(tzinfo=TAIPEI)
    else:
        moment = now.astimezone(TAIPEI)
    minutes = moment.hour * 60 + moment.minute
    if 10 * 60 <= minutes < 17 * 60:
        return 0.65
    if 19 * 60 <= minutes < 20 * 60:
        return 0.8
    if minutes >= 20 * 60 or minutes < 3 * 60:
        return 0.65
    return None


def _discounted(price: int | float, rate: float) -> int:
    return math.floor(price * rate + 0.5)


def enrich_products(
    products: list[dict], session: Any = None, now: datetime | None = None
) -> None:
    """Fill price/discounted_price/picture_url on stock product dicts in place."""
    try:
        index = _load_price_index(session)
    except Exception:  # pragma: no cover - _load_price_index already fails soft
        index = {}
    rate = current_discount_rate(now)
    for product in products:
        entry = index.get(normalize_name(product.get("name") or ""))
        if entry is not None:
            # Fill-missing only: upstream GetStoreDetail values win.
            if product.get("price") is None:
                product["price"] = entry["price"]
            if not product.get("picture_url"):
                product["picture_url"] = entry["picture_url"]
        price = product.get("price")
        product["discounted_price"] = (
            _discounted(price, rate)
            if price is not None and rate is not None
            else None
        )
