"""Shared adapter contract: common error type and the chain descriptor.

Every chain lives in its own subpackage ``adapters/<name>/``:

- ``stock.py`` -- live stock queries.  Only the two plain functions
  below are required; everything else is optional metadata/hooks that
  :class:`Adapter` reads off the module.
- ``catalog.py`` -- the chain's online catalog/price lookups,
  implemented in ``adapters/<name>/`` like the stock queries, by
  calling the chain's official upstream APIs directly.  There is no
  static (pre-generated) catalog anywhere: every lookup below hits
  the network at call time.  The top-level ``catalog/`` package is
  only a thin, chain-agnostic facade over ``Adapter.catalog_*``.

Required (stock):
    ``nearby_stock(latitude, longitude) -> list[dict]``
    ``store_stock(store_id, latitude, longitude) -> dict | None``
    An error class subclassing :class:`AdapterError` (so the CLI can
    catch upstream failures without knowing each chain's type).

Optional stock attributes:
    ``CHAIN``                   chain id (default: folder name with
                                ``_`` -> ``-``, e.g. ``family_mart_tw``
                                -> ``family-mart-tw``)
    ``DISPLAY_NAME``            short name used in warnings
    ``REQUIRES_COORDINATES``    store lookup needs --lat/--lng
    ``DEFAULT_COORDINATES``     (lat, lng) used when store lookup is
                                called without coordinates
    ``search_stores(keyword, latitude, longitude) -> list[dict]``
                                non-default keyword search (default:
                                ``nearby_stock`` filtered by keyword)
    ``nearby_with_warnings(lat, lng) -> (stores, warnings)``
                                encapsulates chain-specific policy
    ``store_with_warnings(store_id, lat, lng) -> (store|None, warnings)``
                                same, for single-store detail

Catalog module contract (``adapters/<name>/catalog.py``), all
optional and all fail-soft (``[]`` / ``None`` on upstream failure):
    ``list_stores() -> list[dict]``
    ``search_stores(keyword) -> list[dict]``
    ``get_store(store_id) -> dict | None``
    ``lookup_product(name) -> dict | None``
    ``get_product_by_id(product_id) -> dict | None``
    ``enrich_products(products, session=None)``
        fill ``price`` / ``discounted_price`` / ``picture_url`` on
        stock product dicts in place via direct upstream lookups
    ``format_catalog_product(raw) -> dict``  (raw upstream item -> output)

Adding a chain therefore means adding one package here -- ``cli/``
and ``catalog/`` never need editing (see ``adapters/registry.py``).
"""

from __future__ import annotations

import importlib
import importlib.util
import unicodedata
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Callable


class AdapterError(RuntimeError):
    """A chain's upstream API failed or returned unexpected data.

    Chain-specific errors (``SevenElevenError``, ``FamilyMartError``,
    ...) subclass this so generic CLI/catalog code can catch every
    chain's failures with a single ``except AdapterError`` while
    existing imports of the concrete names keep working.
    """


class MissingCoordinatesError(AdapterError):
    """Store lookup was called without coordinates the chain requires."""


def normalize_name(name: str) -> str:
    """Normalize a store/product name for matching.

    NFKC-fold, lowercase, and drop whitespace/punctuation so e.g.
    full-width characters and decoration do not defeat matching.
    """
    return "".join(
        c
        for c in unicodedata.normalize("NFKC", name or "").lower()
        if not c.isspace() and not unicodedata.category(c).startswith("P")
    )


def _catalog_module_for(stock: ModuleType | Any) -> Any | None:
    """Resolve ``stock``'s catalog module(-like object), or None.

    Order: an explicit ``catalog`` attribute on the stock object
    (used by tests/fakes), else the ``catalog`` submodule of the
    stock module's package (``adapters.<chain>.catalog``).
    """
    explicit = getattr(stock, "catalog", None)
    if explicit is not None:
        return explicit
    package = getattr(stock, "__package__", None)
    if not package:
        return None
    name = f"{package}.catalog"
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, AttributeError, ValueError):
        return None
    if spec is None:
        return None
    return importlib.import_module(name)


@dataclass(frozen=True)
class Adapter:
    """Descriptor for one chain adapter, built from its stock module."""

    chain: str
    display_name: str
    stock: ModuleType | Any  # module (or module-like object in tests)
    requires_coordinates: bool = False
    default_coordinates: tuple[float, float] | None = None

    # -- stock queries -------------------------------------------------

    def nearby(
        self, latitude: float, longitude: float, limit: int | None = None
    ) -> tuple[list[dict], list[str]]:
        """Return ``(stores, warnings)``; raises :class:`AdapterError`.

        ``limit`` is forwarded to the stock query so adapters can
        slice to the nearest stores *before* per-store enrichment
        (address/price lookups), instead of enriching everything and
        discarding most of it.
        """
        hook: Callable | None = getattr(self.stock, "nearby_with_warnings", None)
        if hook is not None:
            return hook(latitude, longitude)
        return self.stock.nearby_stock(latitude, longitude, limit=limit), []

    def store_detail(
        self,
        store_id: str,
        latitude: float | None,
        longitude: float | None,
    ) -> tuple[dict | None, list[str]]:
        """Return ``(store, warnings)``; raises :class:`AdapterError`."""
        hook: Callable | None = getattr(self.stock, "store_with_warnings", None)
        if hook is not None:
            return hook(store_id, latitude, longitude)

        warnings: list[str] = []
        if latitude is None or longitude is None:
            if self.requires_coordinates:
                raise MissingCoordinatesError(
                    f"{self.chain} store lookup needs --lat and --lng near the store"
                )
            if self.default_coordinates is not None:
                latitude, longitude = self.default_coordinates
                warnings.append(
                    f"{self.display_name}: using default coordinates for store lookup"
                )
        store = self.stock.store_stock(store_id, latitude, longitude)
        return store, warnings

    def search(self, keyword: str, latitude: float, longitude: float) -> list[dict]:
        """Keyword search over stores; default is nearby + name/address filter."""
        hook: Callable | None = getattr(self.stock, "search_stores", None)
        if hook is not None:
            return hook(keyword, latitude, longitude)

        keyword_lower = keyword.lower()
        result = []
        for store in self.stock.nearby_stock(latitude, longitude):
            name = store.get("name") or ""
            address = store.get("address") or ""
            if keyword_lower in name.lower() or keyword_lower in address.lower():
                result.append(store)
        return result

    # -- catalog (implemented online in the adapter's catalog.py)--------

    @property
    def catalog(self) -> Any | None:
        """The adapter's catalog module(-like object), if any."""
        return _catalog_module_for(self.stock)

    def _catalog_call(self, name: str, *args: Any) -> Any:
        catalog = self.catalog
        fn = getattr(catalog, name, None) if catalog is not None else None
        return fn(*args) if fn is not None else None

    def catalog_list_stores(self) -> list[dict]:
        return self._catalog_call("list_stores") or []

    def catalog_search_stores(self, keyword: str) -> list[dict]:
        return self._catalog_call("search_stores", keyword) or []

    def catalog_get_store(self, store_id: str) -> dict | None:
        return self._catalog_call("get_store", store_id)

    def catalog_lookup_product(self, name: str) -> dict | None:
        return self._catalog_call("lookup_product", name)

    def catalog_get_product_by_id(self, product_id: str) -> dict | None:
        return self._catalog_call("get_product_by_id", product_id)

    def format_product(self, product: dict) -> dict:
        """Format a raw catalog product via the adapter's catalog hook."""
        catalog = self.catalog
        hook = getattr(catalog, "format_catalog_product", None) if catalog else None
        if hook is None:
            hook = getattr(self.stock, "format_catalog_product", None)
        if hook is not None:
            return hook(product)
        return {
            "id": product.get("id"),
            "name": product.get("name") or product.get("title"),
            "price": product.get("price"),
            "picture_url": product.get("picture_url"),
        }


def adapter_from_module(stock: ModuleType | Any, chain: str | None = None) -> Adapter:
    """Build an :class:`Adapter` from a stock module (or module-like object).

    A module that already defines ``ADAPTER`` as an :class:`Adapter`
    wins.  Chain id defaults to the module's ``CHAIN`` attribute,
    then to its package name with underscores turned into hyphens.
    """
    existing = getattr(stock, "ADAPTER", None)
    if isinstance(existing, Adapter):
        return existing

    if chain is None:
        chain = getattr(stock, "CHAIN", None)
    if chain is None:
        package = getattr(stock, "__package__", "") or ""
        package = package.rsplit(".", 1)[-1]
        chain = package.replace("_", "-") or "unknown"

    return Adapter(
        chain=chain,
        display_name=getattr(stock, "DISPLAY_NAME", None) or chain,
        stock=stock,
        requires_coordinates=bool(
            getattr(stock, "REQUIRES_COORDINATES", False)
            or getattr(stock, "STORE_REQUIRES_COORDINATES", False)
        ),
        default_coordinates=getattr(stock, "DEFAULT_COORDINATES", None),
    )
