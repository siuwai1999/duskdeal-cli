"""Chain adapter registry: auto-discovery over ``adapters/`` subpackages.

Discovery convention: every subpackage of ``adapters`` that contains a
``stock`` submodule is a chain adapter.  The chain id comes from the
stock module's ``CHAIN`` attribute, falling back to the folder name
with ``_`` -> ``-`` (``family_mart_tw`` -> ``family-mart-tw``).  See
:mod:`adapters.base` for the adapter contract.

``cli/`` and ``catalog/`` only ever talk to this registry, so adding a
chain is: create ``adapters/<name>/stock.py`` -- nothing else changes.
Discovery is lazy (first access) and cached; salt-and-pepper tests can
inject fake adapters with :func:`register` and call
:func:`reset_registry` afterwards.
"""

from __future__ import annotations

import importlib
import importlib.util
import pkgutil
from types import ModuleType
from typing import Any

import adapters
from adapters.base import Adapter, adapter_from_module

_REGISTRY: dict[str, Adapter] | None = None


def _discover() -> dict[str, Adapter]:
    found: dict[str, Adapter] = {}
    for info in pkgutil.iter_modules(adapters.__path__):
        if not info.ispkg:
            continue
        stock_name = f"adapters.{info.name}.stock"
        try:
            spec = importlib.util.find_spec(stock_name)
        except (ImportError, AttributeError, ValueError):
            continue
        if spec is None:
            continue
        stock = importlib.import_module(stock_name)
        adapter = adapter_from_module(stock)
        found[adapter.chain] = adapter
    # Deterministic order regardless of filesystem enumeration order.
    return dict(sorted(found.items()))


def _ensure_loaded() -> dict[str, Adapter]:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = _discover()
    return _REGISTRY


def all_adapters() -> list[Adapter]:
    """All registered adapters, ordered by chain id."""
    return list(_ensure_loaded().values())


def chain_ids() -> list[str]:
    """Registered chain ids, ordered by chain id."""
    return list(_ensure_loaded().keys())


def get(chain: str) -> Adapter:
    """Return the adapter for ``chain`` (KeyError if unknown)."""
    return _ensure_loaded()[chain]


def register(adapter: Adapter) -> Adapter:
    """Register (or replace) an adapter; useful for tests/fakes."""
    _ensure_loaded()[adapter.chain] = adapter
    return adapter


def register_module(stock: ModuleType | Any, chain: str | None = None) -> Adapter:
    """Build an adapter from a stock module(-like object) and register it."""
    return register(adapter_from_module(stock, chain=chain))


def reset_registry() -> None:
    """Forget all adapters; the next access re-runs auto-discovery."""
    global _REGISTRY
    _REGISTRY = None
