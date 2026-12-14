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
from cli.geocode import InvalidCoordinatesError, validate_lat_lng
from output.json import emit

_MODE_ORDER = ("direct", "login", "proxy")


def _version() -> str:
    try:
        return version("duskdeal-cli")
    except PackageNotFoundError:
        return "0.3.1"


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "doctor", help="check install health (version, deps, credentials)"
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="also probe each adapter's live nearby endpoint (network)",
    )
    parser.add_argument("--lat", type=float, default=25.033)
    parser.add_argument("--lng", type=float, default=121.565)
    parser.set_defaults(func=run)


def _adapter_chain(adapter) -> str:
    chain = getattr(adapter, "chain", None)
    if chain:
        return str(chain)
    stock = getattr(adapter, "stock", None)
    stock_chain = getattr(stock, "CHAIN", None)
    if stock_chain:
        return str(stock_chain)
    return type(adapter).__name__


def _mode_summary(adapter, status: dict) -> tuple[str, bool]:
    """Generic ``direct/login/proxy`` availability summary for one adapter.

    Prefers the adapter's declared-mode surface (``modes`` +
    ``mode_available``); falls back to a ``modes`` mapping (or per-mode
    booleans / ``live_ready``) in the hook's status dict for fakes and
    adapters without that surface.  Returns ``(summary, any_available)``.
    """
    declared_raw = getattr(adapter, "modes", None)
    mode_available = getattr(adapter, "mode_available", None)
    if declared_raw is not None and callable(mode_available):
        try:
            declared = {str(m) for m in declared_raw}
        except TypeError:
            declared = set()
        parts: list[str] = []
        any_available = False
        for mode in _MODE_ORDER:
            available = mode in declared
            if available:
                try:
                    available = bool(mode_available(mode))
                except Exception:
                    available = False
            any_available = any_available or available
            parts.append(f"{mode}: {'available' if available else 'unavailable'}")
        return ", ".join(parts), any_available

    modes_map = status.get("modes") if isinstance(status, dict) else None
    parts = []
    any_available = False
    for mode in _MODE_ORDER:
        available = False
        if isinstance(modes_map, dict) and mode in modes_map:
            available = bool(modes_map[mode])
        elif isinstance(status, dict) and isinstance(status.get(mode), bool):
            available = bool(status[mode])
        parts.append(f"{mode}: {'available' if available else 'unavailable'}")
        any_available = any_available or available
    if not any_available and isinstance(status, dict) and status.get("live_ready"):
        any_available = True
    return ", ".join(parts), any_available


def _credential_checks(check) -> None:
    """Per-adapter offline credential checks via the optional hook.

    Adapters without a ``credential_status`` hook (legacy single-mode
    adapters and test fakes) are skipped here; ``--live`` still probes
    them.  Hook-provided detail/message/summary text is passed through
    so chain-specific wording stays in the adapter, not in doctor.
    """
    for adapter in registry.all_adapters():
        hook = getattr(adapter, "credential_status", None)
        if not callable(hook):
            continue
        chain = _adapter_chain(adapter)
        try:
            status = hook()
        except Exception as exc:
            check(f"credentials:{chain}", "warn", str(exc))
            continue
        if status is None:
            continue
        if not isinstance(status, dict):
            status = {"live_ready": bool(status)}
        summary, any_available = _mode_summary(adapter, status)
        parts = [summary] if summary else []
        hook_detail = None
        for key in ("detail", "message", "summary"):
            value = status.get(key)
            if isinstance(value, str) and value.strip():
                hook_detail = value.strip()
                break
        if hook_detail:
            parts.append(hook_detail)
        if not parts:
            parts.append("live_ready" if status.get("live_ready") else "not configured")
        check(
            f"credentials:{chain}",
            "ok" if any_available else "warn",
            "; ".join(parts),
        )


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
            "missing; only needed by adapters that generate credentials "
            "locally — install the optional extra if needed",
        )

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

    _credential_checks(check)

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
