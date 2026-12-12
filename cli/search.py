"""``duskdeal search`` — find stores or products by keyword.

Chain-agnostic: the chains offered and searched come from
``adapters.registry`` (each adapter's ``search`` hook, or the default
nearby-stock keyword filter), so adding a chain needs no change here.
"""

from __future__ import annotations

import argparse

from adapters import registry
from adapters.base import AdapterError
from cli.geocode import AddressNotFoundError, GeocodeError, resolve_coordinates
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("search", help="search stores by name or address")
    parser.add_argument("keyword", help="search keyword for store name or address")
    parser.add_argument(
        "--chain",
        choices=[*registry.chain_ids(), "all"],
        default="all",
        help="convenience store chain to search (default: all)",
    )
    parser.add_argument(
        "--lat",
        type=float,
        default=25.033,
        help="reference latitude for distance calculation (default: Taipei City Hall)",
    )
    parser.add_argument(
        "--lng",
        type=float,
        default=121.565,
        help="reference longitude for distance calculation (default: Taipei City Hall)",
    )
    parser.add_argument(
        "--address",
        help="address to geocode into the reference coordinates "
        "(overrides --lat/--lng)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="maximum number of stores to return (default: 10)",
    )
    parser.set_defaults(func=run)


def _distance_key(store: dict) -> float:
    distance = store.get("distance_m")
    return distance if isinstance(distance, (int, float)) else float("inf")


def _collect(args: argparse.Namespace) -> list[dict]:
    keyword_lower = args.keyword.lower().strip()

    selected = (
        registry.all_adapters()
        if args.chain == "all"
        else [registry.get(args.chain)]
    )

    all_stores: list[dict] = []
    for adapter in selected:
        try:
            all_stores.extend(adapter.search(keyword_lower, args.lat, args.lng))
        except AdapterError:
            continue

    all_stores.sort(key=_distance_key)

    if args.limit is not None:
        all_stores = all_stores[: args.limit]
    return all_stores


def run(args: argparse.Namespace) -> int:
    """Search for stores by keyword and return nearby discounted items."""
    try:
        coords = resolve_coordinates(
            getattr(args, "address", None), args.lat, args.lng
        )
    except AddressNotFoundError as exc:
        emit_error("address_not_found", str(exc))
        return 1
    except GeocodeError as exc:
        emit_error("upstream_error", str(exc))
        return 2
    if coords is not None:
        args.lat, args.lng = coords

    query = {"keyword": args.keyword, "chain": args.chain, "lat": args.lat, "lng": args.lng}
    if getattr(args, "address", None):
        query["address"] = args.address
    emit({
        "command": "search",
        "query": query,
        "stores": _collect(args),
        "warnings": [],
    })
    return 0


def search_stores_by_keyword(
    keyword: str,
    chain: str = "all",
    lat: float = 25.033,
    lng: float = 121.565,
    limit: int = 10,
    address: str | None = None,
) -> list[dict]:
    """Programmatic API for searching stores by keyword.

    Args:
        keyword: Search term (store name or address)
        chain: Store chain id (registered chains or "all")
        lat: Reference latitude
        lng: Reference longitude
        limit: Maximum number of results
        address: Address to geocode into the reference coordinates
            (overrides lat/lng when given)

    Returns:
        List of store dictionaries with near-expiry stock info
    """
    args = argparse.Namespace(
        keyword=keyword, chain=chain, lat=lat, lng=lng, limit=limit,
        address=address,
    )
    coords = resolve_coordinates(address, lat, lng)
    if coords is not None:
        args.lat, args.lng = coords
    return _collect(args)
