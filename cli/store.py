"""``duskdeal store`` — near-expiry stock at one specific store.

Chain-agnostic: the chains offered and dispatched come from
``adapters.registry``, so adding a chain needs no change here.
Per-chain differences (coordinates required vs. defaulted)
live in the adapter descriptor/hooks; see
``adapters.base.Adapter.store_detail``.
"""

from __future__ import annotations

import argparse

from adapters import registry
from adapters.base import AdapterError, MissingCoordinatesError
from cli.geocode import (
    AddressNotFoundError,
    GeocodeError,
    InvalidCoordinatesError,
    resolve_coordinates,
    validate_lat_lng,
)
from output.json import emit, emit_error
from output.slim import slim_payload


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("store", help="near-expiry stock at one store")
    parser.add_argument("chain", choices=registry.chain_ids())
    parser.add_argument("store_id", help="store number / code")
    required_for = [
        a.chain for a in registry.all_adapters() if a.requires_coordinates
    ]
    coord_hint = (
        f" (required for {', '.join(required_for)})" if required_for else ""
    )
    parser.add_argument(
        "--lat",
        type=float,
        help=f"latitude near the store{coord_hint}",
    )
    parser.add_argument(
        "--lng",
        type=float,
        help=f"longitude near the store{coord_hint}",
    )
    parser.add_argument(
        "--address",
        help="address to geocode into coordinates near the store "
        "(overrides --lat/--lng)",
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


def run(args: argparse.Namespace) -> int:
    adapter = registry.get(args.chain)

    # An explicit address resolves to coordinates up front; when it is
    # absent, lat/lng pass through untouched so each adapter keeps its
    # own missing-coordinates policy (required vs. defaulted).
    if not getattr(args, "address", None):
        try:
            validate_lat_lng(args.lat, args.lng)
        except InvalidCoordinatesError as exc:
            emit_error("invalid_coordinates", str(exc))
            return 2
    if getattr(args, "address", None):
        try:
            coords = resolve_coordinates(args.address, args.lat, args.lng)
        except AddressNotFoundError as exc:
            emit_error("address_not_found", str(exc))
            return 1
        except GeocodeError as exc:
            emit_error("upstream_error", str(exc))
            return 2
        if coords is not None:
            args.lat, args.lng = coords

    # Query echo (mirrors nearby/search): the effective reference
    # point after address resolution, falling back to the adapter's
    # default coordinates when either coordinate is missing (7-11
    # defaults both; coordinate-requiring chains error before emit).
    if args.lat is not None and args.lng is not None:
        eff_lat, eff_lng = args.lat, args.lng
    elif getattr(adapter, "default_coordinates", None) is not None:
        eff_lat, eff_lng = adapter.default_coordinates
    else:
        eff_lat, eff_lng = args.lat, args.lng
    query = {
        "chain": args.chain,
        "store_id": args.store_id,
        "lat": eff_lat,
        "lng": eff_lng,
    }
    if getattr(args, "address", None):
        query["address"] = args.address

    try:
        store, warnings = adapter.store_detail(args.store_id, args.lat, args.lng)
    except MissingCoordinatesError as exc:
        emit_error("missing_coordinates", str(exc))
        return 2
    except AdapterError as exc:
        emit_error("upstream_error", str(exc))
        return 2

    if store is None:
        if adapter.requires_coordinates:
            detail = (
                f"no {args.chain} store {args.store_id} "
                "near the given coordinates"
            )
        else:
            detail = f"no {args.chain} store {args.store_id} found"
        emit_error("store_not_found", detail)
        return 1

    emit(slim_payload(
        {"command": "store", "query": query, "store": store, "warnings": warnings},
        compact=getattr(args, "compact", True),
        no_pictures=getattr(args, "no_pictures", False),
        pictures=getattr(args, "pictures", False),
        coordinates=getattr(args, "coordinates", False),
    ))
    return 0
