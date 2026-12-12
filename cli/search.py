"""``duskdeal search`` — find stores by name/address keyword.

Chain-agnostic: the chains offered and searched come from
``adapters.registry`` (each adapter's ``search`` hook, or the default
nearby-stock keyword filter), so adding a chain needs no change here.

Search semantics: matching runs over each chain's official store
directory (nationwide), sorted by distance from the reference point
(``--lat/--lng`` defaults, or ``--address`` geocoded online).  Hits
near the reference point also carry live stock fields merged from
one nearby-stock query; farther hits carry null stock fields.

Failure semantics: if every selected chain fails upstream, the
command emits a single error JSON on stderr and exits 2.  Partial
failures stay exit 0 with warnings in the success payload.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor

from adapters import registry
from adapters.base import AdapterError
from cli.geocode import (
    AddressNotFoundError,
    GeocodeError,
    InvalidCoordinatesError,
    resolve_coordinates,
)
from output.json import emit, emit_error
from output.slim import slim_payload


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError(f"limit must be >= 0, got {value}")
    return number


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "search",
        help="search stores by name or address (nationwide; live stock merged near the reference point)",
    )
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
        type=_non_negative_int,
        default=10,
        help="maximum number of stores to return (default: 10; 0 returns "
        "empty without querying; use --no-limit for all)",
    )
    parser.add_argument(
        "--no-limit", action="store_true",
        help="return all matching stores without a limit (overrides --limit)",
    )
    # --pictures/--coordinates compose under compact (default on);
    # --no-pictures wins over --pictures (see output.slim).
    parser.add_argument(
        "--compact", action="store_true",
        default=True,
        help="strip picture_url and coordinates (default; use "
        "--pictures/--coordinates to add fields back)",
    )
    parser.add_argument(
        "--coordinates", action="store_true",
        help="include latitude/longitude even in compact mode "
        "(picture_url still stripped unless --pictures)",
    )
    parser.add_argument(
        "--pictures", action="store_true",
        help="include picture_url even in compact mode (coordinates "
        "still stripped unless --coordinates)",
    )
    parser.add_argument(
        "--no-pictures", action="store_true",
        help="strip picture_url fields (overrides --pictures)",
    )
    parser.add_argument(
        "--no-cache", action="store_true",
        help="disable the on-disk cache for this run (always query live)",
    )
    parser.set_defaults(func=run)


def _distance_key(store: dict) -> float:
    distance = store.get("distance_m")
    return distance if isinstance(distance, (int, float)) else float("inf")


def _collect(args: argparse.Namespace) -> tuple[list[dict], list[str], bool]:
    """Return (stores, failure_warnings, all_failed)."""
    keyword_lower = args.keyword.lower().strip()

    selected = (
        registry.all_adapters()
        if args.chain == "all"
        else [registry.get(args.chain)]
    )

    def fetch(adapter):
        try:
            return adapter.search_with_warnings(
                keyword_lower, args.lat, args.lng, limit=args.limit
            ), None
        except AdapterError as exc:
            return None, exc

    # Chains are independent upstreams; query them concurrently and
    # reassemble in registry order for deterministic output.
    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        results = list(pool.map(fetch, selected))

    all_stores: list[dict] = []
    warnings: list[str] = []
    successes = 0
    for adapter, (result, exc) in zip(selected, results):
        if exc is not None:
            warnings.append(f"{adapter.display_name}: {exc}")
            continue
        successes += 1
        chain_stores, chain_warnings = result
        # Partial failures (e.g. live-stock merge failed) stay visible
        # as warnings alongside the directory hits they degraded.
        warnings.extend(chain_warnings or [])
        all_stores.extend(chain_stores or [])

    all_stores.sort(key=_distance_key)

    if args.limit is not None:
        all_stores = all_stores[: args.limit]
    return all_stores, warnings, successes == 0


def _resolve_ref_coords(args: argparse.Namespace) -> int | None:
    """Resolve --address into args.lat/lng; return exit code on failure."""
    try:
        coords = resolve_coordinates(
            getattr(args, "address", None), args.lat, args.lng
        )
    except AddressNotFoundError as exc:
        emit_error("address_not_found", str(exc))
        return 1
    except InvalidCoordinatesError as exc:
        emit_error("invalid_coordinates", str(exc))
        return 2
    except GeocodeError as exc:
        emit_error("upstream_error", str(exc))
        return 2
    if coords is not None:
        args.lat, args.lng = coords
    return None


def run(args: argparse.Namespace) -> int:
    """Search for stores by keyword and return nearby discounted items."""
    if getattr(args, "no_limit", False):
        args.limit = None
    exit_code = _resolve_ref_coords(args)
    if exit_code is not None:
        return exit_code

    query = {"keyword": args.keyword, "chain": args.chain, "lat": args.lat, "lng": args.lng}
    if getattr(args, "address", None):
        query["address"] = args.address

    if args.limit == 0:
        emit({
            "command": "search",
            "query": query,
            "stores": [],
            "warnings": [],
        })
        return 0

    stores, failures, all_failed = _collect(args)
    if all_failed:
        emit_error("upstream_error", "; ".join(failures))
        return 2

    emit(slim_payload({
        "command": "search",
        "query": query,
        "stores": stores,
        "warnings": failures,
    }, compact=getattr(args, "compact", True),
        no_pictures=getattr(args, "no_pictures", False),
        pictures=getattr(args, "pictures", False),
        coordinates=getattr(args, "coordinates", False)))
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
        limit: Maximum number of results (must be >= 0)
        address: Address to geocode into the reference coordinates
            (overrides lat/lng when given)

    Returns:
        List of store dictionaries with near-expiry stock info

    Raises:
        ValueError: negative limit
        AdapterError: every selected chain failed upstream
        cli.geocode.GeocodeError: address geocoding failed
    """
    if limit < 0:
        raise ValueError(f"limit must be >= 0, got {limit}")
    args = argparse.Namespace(
        keyword=keyword, chain=chain, lat=lat, lng=lng, limit=limit,
        address=address,
    )
    coords = resolve_coordinates(address, lat, lng)
    if coords is not None:
        args.lat, args.lng = coords
    if limit == 0:
        return []
    stores, failures, all_failed = _collect(args)
    if all_failed:
        raise AdapterError("; ".join(failures))
    return stores
