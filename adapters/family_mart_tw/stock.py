"""Live 友善食光 stock queries for FamilyMart Taiwan.

Upstream: ``POST https://stamp.family.com.tw/api/maps/MapProductInfo``
with a fixed ``ProjectCode`` and coordinates; no login or token needed.
Responses carry product codes, names, and quantities only; prices are
filled in from FamilyMart's official retail-search API directly
(``adapters.family_mart_tw.catalog``).
Stock is discounted to 70% (7折) and the
upstream data syncs roughly every 30 minutes.

Note: the stdlib ``urllib`` client gets its connection dropped by this
endpoint in some environments, so this adapter uses ``requests``.
"""

from __future__ import annotations

import inspect
import math
import threading

import requests

from adapters import cache as disk_cache
from adapters.base import AdapterError, SearchResults, normalize_name
from adapters.family_mart_tw import catalog as family_catalog
from adapters.http_client import http_client

API_URL = "https://stamp.family.com.tw/api/maps/MapProductInfo"
PROJECT_CODE = "202106302"
CHAIN = "family-mart-tw"
DISPLAY_NAME = "FamilyMart"
# The upstream API only queries by coordinates, so store lookup
# requires --lat/--lng near the store (see adapters.base.Adapter).
REQUIRES_COORDINATES = True
DISCOUNT_RATE = 0.7  # 友善食光 (released from 17:00): any near-expiry item returned is 7折

# oldPKey <-> directory (pkeynew) identity mappings learned while a
# store has stock.  The directory carries no oldPKey and the stock
# list omits zero-stock stores, so a sold-out store queried by bare
# oldPKey can only be resolved through a mapping recorded earlier
# (e.g. by a previous search/store query while it had stock).
_ID_MAP_NAMESPACE = "family-id-map"
_ID_MAP_TTL = 30 * 24 * 3600.0

# Online catalog/price sources live in adapters.family_mart_tw.catalog.

_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Origin": "https://www.family.com.tw",
    "Referer": "https://www.family.com.tw/",
}


class FamilyMartError(AdapterError):
    """The FamilyMart upstream API failed or returned unexpected data."""


def nearby_stock(
    latitude: float,
    longitude: float,
    *,
    timeout: float = 20,
    session: requests.Session | None = None,
    limit: int | None = None,
    enrich: bool = True,
    old_pkeys: list[str] | None = None,
    include_zero: bool = False,
    canonicalize_ids: bool = True,
) -> list[dict]:
    """Return nearby stores with their near-expiry stock, nearest first.

    ``limit`` slices to the nearest stores before price enrichment,
    so discarded stores cost no extra lookups.  ``enrich=False``
    skips price lookups entirely (summaries for callers that merge
    across chains and enrich only the final selection).
    ``old_pkeys`` restricts the upstream query to specific stores;
    ``include_zero`` keeps zero-stock rows (default filters them,
    matching the other chain's nearby semantics).
    ``canonicalize_ids`` rewrites each row's stock ``oldPKey`` to the
    directory ``pkeynew`` when that pairing has been learned (the
    emitted ``store_id`` is canonical across paths); internal callers
    that must match or key on the stock id pass ``False``.
    """
    http = http_client(session)
    try:
        response = http.post(
            API_URL,
            json={
                "ProjectCode": PROJECT_CODE,
                "OldPKeys": list(old_pkeys or []),
                "PostInfo": "",
                "Latitude": latitude,
                "Longitude": longitude,
            },
            headers=_HEADERS,
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise FamilyMartError(f"FamilyMart stock query failed: {exc}") from exc

    if payload.get("code") != 1 or not isinstance(payload.get("data"), list):
        raise FamilyMartError(
            f"FamilyMart stock query returned unexpected payload: code={payload.get('code')!r}"
        )

    stores = [_normalize_store(store) for store in payload["data"]]
    stores.sort(key=lambda store: store["distance_m"] if store["distance_m"] is not None else float("inf"))
    # Nearby lists only stores with discounted stock (the 7-ELEVEN
    # adapter filters the same way): zero-stock stores must not
    # consume --limit slots.  Use store/search to check one store.
    if not include_zero:
        stores = [store for store in stores if (store.get("total_qty") or 0) > 0]
    if limit is not None:
        stores = stores[:limit]
    if canonicalize_ids:
        for store in stores:
            _apply_canonical_id(store, http)

    if enrich:
        enrich_stores(stores, latitude, longitude, session=http)
    return stores


def enrich_stores(
    stores: list[dict],
    latitude: float | None = None,
    longitude: float | None = None,
    *,
    session: requests.Session | None = None,
) -> None:
    """Fill prices on already-fetched stores, in place (fail-soft).

    Prices are not in the stock payload; they come from the official
    retail-search API directly (see catalog.enrich_products), under
    that module's short enrichment deadline.  Used for the selected
    store in ``store_stock`` and by the CLI's two-stage nearby flow.
    """
    products = [
        product
        for store in stores
        for category in store.get("categories") or []
        for subcategory in category.get("subcategories") or []
        for product in subcategory.get("products") or []
    ]
    if not products:
        return
    try:
        family_catalog.enrich_products(products, session=http_client(session))
    except Exception:  # pragma: no cover - enrich_products already fails soft
        pass


def _remember_id_mapping(old_key, catalog_entry) -> None:
    """Persist oldPKey -> directory-entry snapshot (fail-soft)."""
    if not old_key or not catalog_entry or not catalog_entry.get("store_id"):
        return
    payload = {
        field: catalog_entry.get(field)
        for field in ("store_id", "name", "address", "latitude", "longitude")
    }
    disk_cache.write_entry(str(old_key), _ID_MAP_NAMESPACE, payload)


def _recall_id_mapping(old_key) -> dict | None:
    """Directory-entry snapshot learned for ``old_key``, or None."""
    if not old_key:
        return None
    payload = disk_cache.read_fresh(
        str(old_key), _ID_MAP_NAMESPACE, ttl=_ID_MAP_TTL
    )
    if isinstance(payload, dict) and payload.get("store_id"):
        return dict(payload)
    return None


def _apply_canonical_id(store: dict, session=None) -> None:
    """Rewrite a stock row's ``store_id`` to the directory pkeynew.

    The stock payload identifies stores by ``oldPKey``, but the
    emitted ``store_id`` is the directory id — canonical across
    search (far/zero hits carry only that), store, and nearby.
    Resolution order: a remembered pairing, then the directory
    entry matching the store name — learned on the spot, so
    canonicalization does not depend on the on-disk id map
    surviving (e.g. ``--no-cache``).  ``session`` may be ``None``
    (the CLI default): the catalog then uses its own shared
    client, so the by-name step must run regardless.  Only when
    the directory has no name match does the row keep the stock
    id, which remains accepted as store input.
    """
    mapped = _recall_id_mapping(store.get("store_id"))
    if mapped and mapped.get("store_id"):
        store["store_id"] = mapped["store_id"]
    else:
        hit = _remember_mapping_by_name(store, session)
        if hit is not None and hit.get("store_id"):
            store["store_id"] = hit["store_id"]


def _catalog_hit_by_name(store: dict, session) -> dict | None:
    """Directory entry whose normalized name matches the store's."""
    name = store.get("name") or ""
    if not name:
        return None
    try:
        hits = family_catalog.search_stores(name, session=session)
    except Exception:
        return None
    for hit in hits or []:
        if normalize_name(hit.get("name") or "") == normalize_name(name):
            return hit
    return None


def _remember_mapping_by_name(store: dict, session) -> dict | None:
    """Learn oldPKey->pkeynew for a stocked store via its directory
    name; returns the directory hit (usable even when the learned
    mapping itself cannot be persisted, e.g. ``--no-cache``)."""
    hit = _catalog_hit_by_name(store, session)
    if hit is not None:
        _remember_id_mapping(store.get("store_id"), hit)
    return hit


def _catalog_hit_from_specific(old_key, latitude, longitude, session) -> dict | None:
    """Resolve a bare oldPKey to a directory entry via a specific query.

    The ``OldPKeys``-restricted upstream query returns the requested
    store's identity even when the nearby-all list omits it (zero
    stock).  Only the identity (name/address/coordinates) is taken
    from that row — its stock figures are not trusted (the specific
    endpoint can serve stale snapshots for stores absent from the
    current sync); the caller re-queries stock at the resolved
    coordinates to decide stocked vs zero.  The directory entry for
    the name (authoritative pkeynew + coordinates) wins when found,
    and the pairing is remembered as an id mapping.
    """
    try:
        rows = nearby_stock(
            latitude,
            longitude,
            session=session,
            enrich=False,
            old_pkeys=[str(old_key)],
            include_zero=True,
            canonicalize_ids=False,
        )
    except Exception:
        return None
    row = next(
        (s for s in rows if str(s.get("store_id")) == str(old_key)), None
    )
    if row is None:
        return None
    name = row.get("name") or ""
    if name:
        try:
            hits = family_catalog.search_stores(name, session=session)
        except Exception:
            hits = []
        for hit in hits or []:
            if normalize_name(hit.get("name") or "") == normalize_name(name):
                _remember_id_mapping(old_key, hit)
                return hit
    return {
        "store_id": row.get("store_id"),
        "name": row.get("name"),
        "address": row.get("address"),
        "latitude": row.get("latitude"),
        "longitude": row.get("longitude"),
    }


def store_stock(
    store_id: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = 20,
    session: requests.Session | None = None,
) -> dict | None:
    """Return near-expiry stock for one store, or None if not found nearby.

    The upstream API only queries by coordinates, so the store is
    matched by its ``oldPKey`` among the nearby results; pass
    coordinates at (or near) the store.

    The catalog directory id (``pkeynew``, as returned by ``search``
    for stores far from the reference point) is also accepted: it is
    resolved through the catalog entry's coordinates + name back to
    the stock ``oldPKey`` entry.  A catalog-known store that the
    (successful) stock query omits has zero stock — the upstream
    omits zero-stock stores — and is returned as a zero-stock store
    rather than ``None``.  A bare ``oldPKey`` (the directory carries
    no such mapping) resolves through the on-disk id mapping learned
    while the store had stock (see ``_remember_id_mapping``), or —
    failing that — identity from a specific ``OldPKeys`` query
    resolved to a directory entry by name
    (``_catalog_hit_from_specific``); the stock decision always comes
    from a nearby-all query at the resolved coordinates.
    """
    # Scan unenriched: nearby payloads may list many stores, but only
    # the matched one (below) pays for price enrichment.
    for store in nearby_stock(
        latitude, longitude, timeout=timeout, session=session, enrich=False,
        canonicalize_ids=False,
    ):
        if store["store_id"] == store_id:
            # Learn the directory mapping now, while the store has
            # stock, so a later sold-out query by this oldPKey can
            # still resolve to a zero-stock store below; this also
            # canonicalizes the emitted id (by-name resolution
            # applies even when the id map cannot persist).
            _apply_canonical_id(store, http_client(session))
            enrich_stores([store], latitude, longitude, session=session)
            return store

    try:
        catalog_hit = family_catalog.get_store(str(store_id), session=session)
    except Exception:
        catalog_hit = None
    if not catalog_hit:
        # Bare oldPKey input: recall the directory entry learned
        # while this store had stock (fresh directory entry for the
        # mapped pkeynew wins over the remembered snapshot).
        mapped = _recall_id_mapping(store_id)
        if mapped is not None:
            fresh = None
            try:
                fresh = family_catalog.get_store(
                    mapped["store_id"], session=session
                )
            except Exception:
                fresh = None
            catalog_hit = fresh or mapped
    if not catalog_hit:
        # Last resort for a bare oldPKey: identity via the specific
        # OldPKeys query, resolved to a directory entry by name.
        catalog_hit = _catalog_hit_from_specific(
            store_id, latitude, longitude, session
        )
    if (
        catalog_hit
        and catalog_hit.get("latitude") is not None
        and catalog_hit.get("longitude") is not None
    ):
        for store in nearby_stock(
            catalog_hit["latitude"],
            catalog_hit["longitude"],
            timeout=timeout,
            session=session,
            enrich=False,
            canonicalize_ids=False,
        ):
            if normalize_name(store.get("name") or "") == normalize_name(
                catalog_hit.get("name") or ""
            ):
                # The lookup above was centered on the store itself, so
                # its distance_m is ~0; recompute it relative to the
                # caller's reference point like every other path.
                recomputed = _distance_m(
                    latitude,
                    longitude,
                    store.get("latitude"),
                    store.get("longitude"),
                )
                if recomputed is not None:
                    store["distance_m"] = recomputed
                _remember_id_mapping(store.get("store_id"), catalog_hit)
                store["store_id"] = (
                    catalog_hit.get("store_id") or store["store_id"]
                )
                enrich_stores([store], latitude, longitude, session=session)
                return store
        # The catalog knows this store, and the stock query centered
        # on it succeeded without listing it: the upstream omits
        # zero-stock stores, so the store exists with zero stock —
        # report that instead of a misleading store_not_found.
        return _zero_stock_store(catalog_hit, latitude, longitude)
    return None


def _zero_stock_store(catalog_hit: dict, latitude, longitude) -> dict:
    """Zero-stock store synthesized from a catalog directory entry."""
    return {
        "chain": CHAIN,
        "store_id": catalog_hit.get("store_id"),
        "name": catalog_hit.get("name"),
        "address": catalog_hit.get("address"),
        "latitude": catalog_hit.get("latitude"),
        "longitude": catalog_hit.get("longitude"),
        "distance_m": _distance_m(
            latitude,
            longitude,
            catalog_hit.get("latitude"),
            catalog_hit.get("longitude"),
        ),
        "updated_at": None,
        "discount_rate": DISCOUNT_RATE,
        "total_qty": 0,
        "categories": [],
        "stock_source": "live",
    }


def _normalize_store(store: dict) -> dict:
    categories = []
    for category in store.get("info") or []:
        subcategories = []
        for subcategory in category.get("categories") or []:
            products = [
                {
                    "code": product.get("code"),
                    "name": product.get("name"),
                    "qty": product.get("qty", 0),
                    # Filled by catalog.enrich_products after normalization.
                    "price": None,
                    "discounted_price": None,
                    "picture_url": None,
                }
                for product in subcategory.get("products") or []
                if product.get("qty", 0) > 0
            ]
            if products:
                subcategories.append(
                    {
                        "code": subcategory.get("code"),
                        "name": subcategory.get("name"),
                        "qty": sum(product["qty"] for product in products),
                        "products": products,
                    }
                )
        if subcategories:
            categories.append(
                {
                    "code": category.get("code"),
                    "name": category.get("name"),
                    "qty": sum(sub["qty"] for sub in subcategories),
                    "subcategories": subcategories,
                }
            )

    return {
        "chain": CHAIN,
        "store_id": store.get("oldPKey"),
        "name": store.get("name"),
        "address": store.get("address"),
        "latitude": store.get("latitude"),
        "longitude": store.get("longitude"),
        "distance_m": store.get("distance"),
        "updated_at": store.get("updateDate"),
        "discount_rate": DISCOUNT_RATE,
        "total_qty": sum(category["qty"] for category in categories),
        "categories": categories,
        "stock_source": "live",
    }


def _distance_m(lat, lng, store_lat, store_lng) -> float | None:
    if store_lat is None or store_lng is None:
        return None
    try:
        lat1, lon1 = float(lat), float(lng)
        lat2, lon2 = float(store_lat), float(store_lng)
    except (TypeError, ValueError):
        return None
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(6371 * c * 1000, 1)


# Hits within this distance of the reference point get live stock
# merged in (one nearby query); farther hits keep directory fields
# with null stock fields instead of paying for a stock lookup.
_SEARCH_MERGE_RADIUS_M = 3000.0


def search_stores(
    keyword: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = 20,
    session: requests.Session | None = None,
    limit: int | None = None,
) -> list[dict]:
    """Nationwide keyword search with live stock merged near the reference.

    Store matching runs over the official online store list
    (``catalog.search_stores``), so a keyword can hit stores anywhere
    in Taiwan.  Hits are sorted by distance and sliced to ``limit``
    *before* any stock is merged or enriched.  The nearby-stock call
    runs concurrently with the directory search (independent
    upstreams) and unenriched; only surviving near hits merge its
    fields (matched by normalized store name, since the directory's
    ``pkeynew`` is not always the stock ``oldPKey``), and only merged
    hits are price-enriched.  Farther hits carry the stock fields as
    ``None``/``[]`` rather than guessed zeros.
    """
    http = http_client(session)
    # Nearby summary in a daemon thread: independent of the directory
    # search, and discarded without joining when no hit needs it (a
    # pool worker would still be joined at interpreter exit).
    summary_box: dict = {}

    def fetch_summary() -> None:
        kwargs: dict = {}
        try:
            params = inspect.signature(nearby_stock).parameters
        except (TypeError, ValueError):  # pragma: no cover - defensive
            params = {}
        accepts_kwargs = any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        if "enrich" in params or accepts_kwargs:
            kwargs["enrich"] = False
        if "canonicalize_ids" in params or accepts_kwargs:
            kwargs["canonicalize_ids"] = False
        try:
            summary_box["result"] = nearby_stock(
                latitude, longitude, timeout=timeout, session=http, **kwargs
            )
        except BaseException as exc:  # merged stock is fail-soft
            summary_box["error"] = exc

    summary_thread = threading.Thread(target=fetch_summary, daemon=True)
    summary_thread.start()
    hits = family_catalog.search_stores(keyword, session=http)
    if not hits:
        return SearchResults([])

    for hit in hits:
        hit["distance_m"] = _distance_m(
            latitude, longitude, hit.get("latitude"), hit.get("longitude")
        )
    hits.sort(
        key=lambda h: h["distance_m"] if h.get("distance_m") is not None else float("inf")
    )
    if limit is not None:
        hits = hits[:limit]

    stock_by_name: dict[str, dict] = {}
    near = [
        hit
        for hit in hits
        if hit.get("distance_m") is not None and hit["distance_m"] <= _SEARCH_MERGE_RADIUS_M
    ]
    warnings: list[str] = []
    merge_succeeded = False
    if near:
        summary_thread.join()
        if "error" in summary_box:
            # Fail-soft merge, but never silent: null stock fields
            # alone are indistinguishable from far-away hits.
            warnings.append(
                f"{DISPLAY_NAME}: nearby stock merge failed: {summary_box['error']}"
            )
            nearby = []
        else:
            nearby = summary_box.get("result") or []
            merge_succeeded = True
        stock_by_name = {
            normalize_name(store.get("name") or ""): store for store in nearby
        }

    merged: list[dict] = []
    for hit in hits:
        match = stock_by_name.get(normalize_name(hit.get("name") or ""))
        if match is not None:
            # The directory id (pkeynew) cannot always be used with
            # the stock API, but it is the canonical emitted
            # store_id (far/zero hits carry only that), so merged
            # hits keep it; store_stock accepts either id.  Also
            # remember the oldPKey -> directory pairing (snapshot
            # is the hit) so a later sold-out store query by
            # oldPKey resolves back to this directory entry.
            _remember_id_mapping(match.get("store_id"), dict(hit))
            for field in (
                "total_qty", "categories", "discount_rate",
                "stock_source", "updated_at",
            ):
                hit[field] = match.get(field)
            if match.get("distance_m") is not None:
                hit["distance_m"] = match["distance_m"]
            merged.append(hit)
        elif merge_succeeded and (
            hit.get("distance_m") is not None
            and hit["distance_m"] <= _SEARCH_MERGE_RADIUS_M
        ):
            # Near hit, queried, but absent from the nearby list: the
            # upstream omits zero-stock stores, so this is a queried
            # zero — distinct from far hits whose stock was never
            # queried (null fields below).  The directory (pkeynew) id
            # is kept; store_stock resolves it via the catalog.
            hit["total_qty"] = 0
            hit["categories"] = []
            hit["discount_rate"] = DISCOUNT_RATE
            hit["stock_source"] = "live"
            hit["updated_at"] = None
        else:
            hit["total_qty"] = None
            hit["categories"] = []
            hit["discount_rate"] = DISCOUNT_RATE
            hit["stock_source"] = None
            hit["updated_at"] = None
    enrich_stores(merged, latitude, longitude, session=http)
    return SearchResults(hits, warnings=warnings)


MODE_HANDLERS = {"direct": {"nearby": nearby_stock, "store": store_stock, "search": None}}
