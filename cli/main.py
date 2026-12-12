"""Entry point: ``duskdeal <subcommand>``."""

from __future__ import annotations

import argparse
import sys
from importlib.metadata import PackageNotFoundError, version

from cli import doctor, nearby, search, setup_cmd, store
from output.json import emit_error


def _version() -> str:
    try:
        return version("duskdeal-cli")
    except PackageNotFoundError:
        return "0.1.0"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="duskdeal",
        description="Discover discounted and near-expiry food across convenience stores.",
    )
    parser.add_argument(
        "--version", action="version", version=f"duskdeal {_version()}"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    doctor.register(subparsers)
    nearby.register(subparsers)
    search.register(subparsers)
    store.register(subparsers)
    setup_cmd.register(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except NotImplementedError as exc:
        emit_error("not_implemented", str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
