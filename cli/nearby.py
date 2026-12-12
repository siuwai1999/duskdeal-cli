"""``duskdeal nearby`` — near-expiry stock at stores near a location.

Chain-agnostic: the chains offered and dispatched come from
``adapters.registry``, so adding a chain needs no change here.
The location can be given as ``--lat/--lng`` or as ``--address``
(resolved online to coordinates; see ``cli.geocode``).

Failure semantics: if every selected chain fails upstream, the
command emits a single error JSON on stderr and exits 2 (so scripts
can distinguish "upstream down" from "no stock").  Partial failures
(some chain succeeded) stay exit 0 with per-chain `error:` warnings
in the success payload.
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
    parser.add_argument(
        "--limit", type=_non_negative_int, default=5,
        help="maximum number of stores to return (default: 5; 0 returns "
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


def run(args: argparse.Namespace) -> int:
    if getattr(args, "no_limit", False):
        args.limit = None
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
    if coords is None:
        emit_error(
            "missing_coordinates",
            "nearby needs --lat and --lng, or --address",
        )
        return 2
    args.lat, args.lng = coords

    query = {"lat": args.lat, "lng": args.lng, "chain": args.chain}
    if getattr(args, "address", None):
        query["address"] = args.address

    if args.limit == 0:
        emit({
            "command": "nearby",
            "query": query,
            "stores": [],
            "warnings": [],
        })
        return 0

    warnings: list[str] = []
    failures: list[str] = []
    stores: list[dict] = []
    successes = 0

    selected = (
        registry.all_adapters()
        if args.chain == "all"
        else [registry.get(args.chain)]
    )
    # Two-stage enrichment: with several chains and a limit, each
    # chain first returns unenriched summaries capped at ``limit``;
    # after the cross-chain merge/slice below, only the winning stores
    # pay for address/price enrichment (the rest would be discarded).
    two_stage = args.limit is not None and len(selected) > 1

    def fetch(adapter):
        try:
            return adapter.nearby(
                args.lat, args.lng,
                limit=args.limit, enrich=not two_stage,
            ), None
        except AdapterError as exc:
            return None, exc

    # Chains are independent upstreams; query them concurrently and
    # reassemble in registry order for deterministic output.
    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        results = list(pool.map(fetch, selected))

    for adapter, (result, exc) in zip(selected, results):
        if exc is not None:
            failures.append(f"{adapter.display_name}: {exc}")
            warnings.append(f"{adapter.display_name} error: {exc}")
            continue
        chain_stores, chain_warnings = result
        successes += 1
        stores.extend(chain_stores)
        warnings.extend(chain_warnings)

    if successes == 0:
        emit_error("upstream_error", "; ".join(failures))
        return 2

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

    if two_stage and stores:
        by_chain: dict[str, list[dict]] = {}
        for store in stores:
            by_chain.setdefault(store.get("chain") or "", []).append(store)
        adapters_by_chain = {a.chain: a for a in selected}
        for chain, group in by_chain.items():
            adapter = adapters_by_chain.get(chain)
            if adapter is None:
                continue
            try:
                adapter.enrich_stores(group, args.lat, args.lng)
            except Exception as exc:  # enrichment is fail-soft per chain
                warnings.append(f"{adapter.display_name} enrichment failed: {exc}")

    emit(slim_payload({
        "command": "nearby",
        "query": query,
        "stores": stores,
        "warnings": warnings,
    }, compact=getattr(args, "compact", True),
        no_pictures=getattr(args, "no_pictures", False),
        pictures=getattr(args, "pictures", False),
        coordinates=getattr(args, "coordinates", False)))
    return 0
