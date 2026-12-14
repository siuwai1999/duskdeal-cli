"""Online store catalog for PX Mart Taiwan (direct upstream).

The store directory comes from the same nationwide payload as the
stock snapshot (``adapters.pxmart_tw.stock._fetch_stores``) with the
stock fields stripped, so it works all day — including outside the
18:00-22:00 stock query window, when the upstream still returns the
directory with null stock.  Authentication is identical to stock:
the PX Pay *app* token from ``DUSKDEAL_PXMART_TOKEN``.

There are no product lookups: the upstream stock items carry only
``itemName``/``quantity`` (no price, code or image), so
``lookup_product`` / ``get_product_by_id`` / ``enrich_products`` are
intentionally absent and the generic catalog facade reports ``None``.

All functions fail soft (``[]`` / ``None``) when the upstream is
unreachable or no token is configured.
"""

from __future__ import annotations

from adapters.base import normalize_name
from adapters.pxmart_tw import stock as pxmart_stock


def _normalize_catalog_store(raw: dict) -> dict:
    return {
        "store_id": str(raw.get("storeNo") or "") or None,
        "name": raw.get("storeName"),
        "address": raw.get("address"),
        # mapX is latitude / mapY is longitude upstream (see stock.py).
        "latitude": pxmart_stock._as_float(raw.get("mapX")),
        "longitude": pxmart_stock._as_float(raw.get("mapY")),
        "chain": pxmart_stock.CHAIN,
    }


def _all_stores(session=None, token: str | None = None) -> list[dict]:
    try:
        raw_stores, _fetched_at = pxmart_stock._fetch_stores(
            session, token=token
        )
    except Exception:
        return []
    return [_normalize_catalog_store(raw) for raw in raw_stores]


def list_stores(session=None, token: str | None = None) -> list[dict]:
    return [dict(store) for store in _all_stores(session, token=token)]


def search_stores(keyword: str, session=None, token: str | None = None) -> list[dict]:
    if not keyword:
        return []
    needle = normalize_name(keyword)
    return [
        dict(store)
        for store in _all_stores(session, token=token)
        if needle in normalize_name(store.get("name") or "")
        or needle in normalize_name(store.get("address") or "")
    ]


def get_store(store_id: str, session=None, token: str | None = None) -> dict | None:
    if not store_id:
        return None
    for store in _all_stores(session, token=token):
        if store["store_id"] == str(store_id):
            return dict(store)
    return None
