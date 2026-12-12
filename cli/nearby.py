"""``duskdeal nearby`` — near-expiry stock at stores near a location.

Chain-agnostic: the chains offered and dispatched come from
``adapters.registry``, so adding a chain needs no change here.
"""

from __future__ import annotations

import argparse

from adapters import registry
from adapters.base import AdapterError
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("nearby", help="near-expiry stock near a location")
    parser.add_argument("--lat", type=float, required=True, help="latitude")
    parser.add_argument("--lng", type=float, required=True, help="longitude")
    parser.add_argument(
        "--chain",
        choices=[*registry.chain_ids(), "all"],
        default="all",
        help="convenience store chain (default: all)",
    )
    parser.add_argument("--limit", type=int, default=None, help="max stores to return")
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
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

    if args.limit is not None:
        stores = stores[: args.limit]

    emit({
        "command": "nearby",
        "query": {"lat": args.lat, "lng": args.lng, "chain": args.chain},
        "stores": stores,
        "warnings": warnings,
    })
    return 0
