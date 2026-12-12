"""``duskdeal doctor`` — one-shot install health check (offline by default)."""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from adapters import cache as disk_cache
from adapters import registry
from adapters.seven_eleven_tw import auth
from cli.geocode import InvalidCoordinatesError, validate_lat_lng
from output.json import emit


def _version() -> str:
    try:
        return version("duskdeal-cli")
    except PackageNotFoundError:
        return "0.3.1"


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "doctor", help="check install health (version, deps, broker, credentials)"
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="also probe each adapter's live nearby endpoint (network)",
    )
    parser.add_argument("--lat", type=float, default=25.033)
    parser.add_argument("--lng", type=float, default=121.565)
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    checks: list[dict] = []

    def check(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})

    check("version", "ok", _version())

    py_version = sys.version_info
    py_str = f"{py_version.major}.{py_version.minor}.{py_version.micro}"
    if py_version >= (3, 11):
        check("python", "ok", py_str)
    else:
        check("python", "fail", f"{py_str} (< 3.11)")

    if importlib.util.find_spec("requests") is not None:
        check("requests", "ok", "installed")
    else:
        check("requests", "fail", "missing; reinstall duskdeal-cli")

    if importlib.util.find_spec("cryptography") is not None:
        check("cryptography", "ok", "installed")
    else:
        check(
            "cryptography",
            "warn",
            "missing; only needed for the local 7-ELEVEN token path — "
            "install the optional 'seven-eleven' extra "
            "('duskdeal-cli[seven-eleven]') if needed",
        )

    broker_url = auth.get_token_broker_url()
    if broker_url:
        check("broker", "ok", broker_url)
    else:
        check("broker", "warn", "disabled via DUSKDEAL_711_TOKEN_URL")

    cache_status = disk_cache.cache_status()
    if cache_status["enabled"]:
        check(
            "cache",
            "ok",
            f"{cache_status['dir']} ({len(cache_status['entries'])} entries)",
        )
    else:
        check(
            "cache",
            "warn",
            f"disabled via DUSKDEAL_NO_CACHE; dir: {cache_status['dir']}",
        )

    if auth.credential_status()["live_ready"]:
        check("credentials", "ok", "live_ready")
    else:
        check(
            "credentials",
            "warn",
            "no live 7-ELEVEN credentials configured "
            "(broker/public paths may still work)",
        )

    entry_point = shutil.which("duskdeal")
    if not entry_point and Path(sys.argv[0]).name.removesuffix(".exe") == "duskdeal":
        # Invoked via a venv/tool binary that is not on PATH.
        entry_point = sys.argv[0]
    if entry_point:
        check("entry_point", "ok", entry_point)
    else:
        check(
            "entry_point",
            "warn",
            "duskdeal not on PATH; running via python -m cli.main?",
        )

    if getattr(args, "live", False):
        lat = getattr(args, "lat", 25.033)
        lng = getattr(args, "lng", 121.565)
        try:
            validate_lat_lng(lat, lng)
        except InvalidCoordinatesError as exc:
            check("live", "fail", f"invalid coordinates: {exc}")
        else:
            adapters = registry.all_adapters()
            succeeded = 0
            for adapter in adapters:
                try:
                    adapter.nearby(lat, lng, limit=1)
                    succeeded += 1
                except Exception:
                    continue
            if adapters and succeeded == len(adapters):
                check(
                    "live", "ok", f"{succeeded}/{len(adapters)} adapters responded"
                )
            elif succeeded == 0:
                check("live", "fail", f"0/{len(adapters)} adapters responded")
            else:
                check(
                    "live",
                    "fail",
                    f"{succeeded}/{len(adapters)} adapters responded "
                    "(all must respond)",
                )

    ok = all(c["status"] != "fail" for c in checks)
    emit({"command": "doctor", "ok": ok, "checks": checks})
    return 0 if ok else 1
