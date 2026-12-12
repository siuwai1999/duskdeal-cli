"""``duskdeal nearby`` — near-expiry stock at stores near a location.

Chain-agnostic: the chains offered and dispatched come from
``adapters.registry``, so adding a chain needs no change here.
The location can be given as ``--lat/--lng`` or as ``--address``
(resolved online to coordinates; see ``cli.geocode``).
"""

from __future__ import annotations

import argparse

from adapters import registry
from adapters.base import AdapterError
from cli.geocode import AddressNotFoundError, GeocodeError, resolve_coordinates
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("nearby", help="near-expiry stock near a location")
    parser.add_argument("--lat", type=float, help="latitude (or use --address)")
    parser.add_argument("--lng", type=float, help="longitude (or use --address)")
    parser.add_argument(
        "--address",
        help="address to geocode into coordinates, e.g. "
        "'高雄市鹽埕區大勇路106號' (overrides --lat/--lng)",
    )
    parser.add_argument(
        "--chain",
        choices=[*registry.chain_ids(), "all"],
        default="all",
        help="convenience store chain (default: all)",
    )
    parser.add_argument("--limit", type=int, default=None, help="max stores to return")
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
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
    if coords is None:
        emit_error(
            "missing_coordinates",
            "nearby needs --lat and --lng, or --address",
        )
        return 2
    args.lat, args.lng = coords

    warnings: list[str] = []
    stores: list[dict] = []

    selected = (
        registry.all_adapters()
        if args.chain == "all"
        else [registry.get(args.chain)]
    )
    for adapter in selected:
        try:
            chain_stores, chain_warnings = adapter.nearby(args.lat, args.lng)
        except AdapterError as exc:
            emit_error("upstream_error", str(exc))
            warnings.append(f"{adapter.display_name} error: {exc}")
            continue
        stores.extend(chain_stores)
        warnings.extend(chain_warnings)

    # Merge chains by distance before limiting, so `--chain all
    # --limit N` returns the N nearest stores overall instead of
    # truncating whichever chain happens to be concatenated first.
    stores.sort(
        key=lambda s: s["distance_m"]
        if isinstance(s.get("distance_m"), (int, float))
        else float("inf")
    )

    if args.limit is not None:
        stores = stores[: args.limit]

    query = {"lat": args.lat, "lng": args.lng, "chain": args.chain}
    if getattr(args, "address", None):
        query["address"] = args.address
    emit({
        "command": "nearby",
        "query": query,
        "stores": stores,
        "warnings": warnings,
    })
    return 0
