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
    ``nearby_stock(latitude, longitude, limit=None, enrich=True)``
        ``limit`` slices nearest-first before enrichment;
        ``enrich=False`` skips optional address/price enrichment
        (bare summaries for cross-chain merge-then-enrich flows)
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
    ``search_stores(keyword, latitude, longitude, limit=None)``
                                non-default keyword search (default:
                                ``nearby_stock`` filtered by keyword);
                                ``limit`` slices directory hits by
                                distance before stock merging.  Return
                                a :class:`SearchResults` to surface
                                partial (stock-merge) failures as
                                warnings instead of silently returning
                                directory hits with null stock fields
    ``enrich_stores(stores, latitude, longitude)``
                                fill address/price fields on fetched
                                summaries in place (second phase of
                                two-stage nearby)
    ``nearby_with_warnings(lat, lng) -> (stores, warnings)``
                                encapsulates chain-specific policy
    ``store_with_warnings(store_id, lat, lng) -> (store|None, warnings)``
                                same, for single-store detail
    ``MODE_HANDLERS``         ``{mode: {"nearby": fn, "store": fn,
                                "search": fn|None}}`` declaring how each
                                mode (``direct``/``login``/``proxy``, tried
                                in that order) serves each operation;
                                handler signatures match ``nearby_stock`` /
                                ``store_stock`` / ``search_stores`` above.
                                Absent = legacy single direct mode.
    ``has_login_credentials()`` / ``proxy_available()``
                                optional predicates the mode resolver
                                consults for login/proxy availability
                                (absent = available); ``credential_status()``
                                is an optional status hook for doctor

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
import inspect
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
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


class AuthMissingError(AdapterError):
    """No credentials are configured for the attempted mode.

    One of the only two errors that let the mode resolver fall back
    to the next mode (see ``MODE_ORDER``).
    """


class AuthExpiredError(AdapterError):
    """Configured credentials are present but no longer valid.

    One of the only two errors that let the mode resolver fall back
    to the next mode (see ``MODE_ORDER``).
    """


class Mode(StrEnum):
    """How an adapter obtains its data."""

    DIRECT = "direct"
    LOGIN = "login"
    PROXY = "proxy"


MODE_ORDER: tuple[Mode, ...] = (Mode.DIRECT, Mode.LOGIN, Mode.PROXY)


class SearchResults(list):
    """A store list carrying non-fatal ``warnings``.

    Search hooks return this when the directory search succeeded but
    an optional follow-up (live-stock merging) failed for some hits:
    the hits are still returned (with null stock fields where the
    merge failed) and the caller surfaces ``warnings`` instead of
    silently presenting nulls.  Behaves exactly like a plain list
    otherwise, so existing consumers are unaffected.
    """

    def __init__(self, stores=(), warnings=()):
        super().__init__(stores)
        self.warnings = list(warnings)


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


def _accepts(fn: Callable, name: str) -> bool:
    """True when ``fn`` can be called with keyword ``name``.

    Lets the descriptor forward new optional keywords (``limit``,
    ``enrich``) only to adapters/fakes that declare them (or accept
    ``**kwargs``), keeping older stock modules working unchanged.
    """
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return True
    return name in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _call_nearby_stock(stock: Any, latitude: float, longitude: float, limit, enrich) -> list[dict]:
    kwargs: dict[str, Any] = {}
    if _accepts(stock.nearby_stock, "limit"):
        kwargs["limit"] = limit
    if _accepts(stock.nearby_stock, "enrich"):
        kwargs["enrich"] = enrich
    return stock.nearby_stock(latitude, longitude, **kwargs)


class _ModeUnavailable(Exception):
    """Internal: the selected mode has no handler for this operation."""


_NO_SEARCH_HANDLER = object()


def _legacy_nearby_handler(stock: Any) -> Callable:
    """Direct nearby handler from legacy hooks (looked up at call time)."""

    def handler(latitude, longitude, limit=None, enrich=True):
        hook = getattr(stock, "nearby_with_warnings", None)
        if callable(hook):
            kwargs: dict[str, Any] = {}
            if _accepts(hook, "limit"):
                kwargs["limit"] = limit
            if _accepts(hook, "enrich"):
                kwargs["enrich"] = enrich
            return hook(latitude, longitude, **kwargs)
        return _call_nearby_stock(stock, latitude, longitude, limit, enrich)

    return handler


def _legacy_store_handler(stock: Any) -> Callable:
    """Direct store handler from legacy hooks (looked up at call time).

    Tagged ``_duskdeal_store_hook_style`` when a ``store_with_warnings``
    hook exists at normalization time: such hooks accept ``None``
    coordinates and do their own defaulting, so ``store_detail`` must
    not apply its default/missing-coordinates handling before them
    (exactly as before modes existed).
    """

    def handler(store_id, latitude, longitude):
        hook = getattr(stock, "store_with_warnings", None)
        if callable(hook):
            return hook(store_id, latitude, longitude)
        return stock.store_stock(store_id, latitude, longitude)

    handler._duskdeal_store_hook_style = callable(  # type: ignore[attr-defined]
        getattr(stock, "store_with_warnings", None)
    )
    return handler


def _legacy_search_handler(stock: Any) -> Callable:
    """Direct search handler from the legacy ``search_stores`` hook.

    Returns the ``_NO_SEARCH_HANDLER`` sentinel when the module has
    no such hook, so the caller falls back to nearby filtering.
    """

    def handler(keyword, latitude, longitude, limit=None):
        hook = getattr(stock, "search_stores", None)
        if callable(hook):
            kwargs = {"limit": limit} if _accepts(hook, "limit") else {}
            return hook(keyword, latitude, longitude, **kwargs)
        return _NO_SEARCH_HANDLER

    return handler


def _normalize_mode_handlers(stock: Any) -> dict[Mode, dict[str, Callable | None]]:
    """Resolve a stock module's mode declarations to ``Mode`` keys.

    Without ``MODE_HANDLERS`` the module is a legacy single-direct
    adapter composed from ``nearby_stock`` / ``store_stock`` /
    ``search_stores`` (plus the ``*_with_warnings`` hooks).  When
    ``MODE_HANDLERS`` is declared, string keys become :class:`Mode`
    values and missing operations of a declared *direct* mode are
    supplemented from those same legacy hooks; other modes keep
    ``None`` for operations they do not offer.
    """
    raw = getattr(stock, "MODE_HANDLERS", None)
    if raw is None:
        return {
            Mode.DIRECT: {
                "nearby": _legacy_nearby_handler(stock),
                "store": _legacy_store_handler(stock),
                "search": _legacy_search_handler(stock),
            }
        }
    handlers: dict[Mode, dict[str, Callable | None]] = {}
    items = raw.items() if isinstance(raw, dict) else []
    for key, ops in items:
        try:
            mode = Mode(key)  # accepts "direct" and Mode.DIRECT alike
        except (TypeError, ValueError):
            continue
        if isinstance(ops, dict):
            get_op = ops.get
        else:
            get_op = lambda name, _ops=ops: getattr(_ops, name, None)  # noqa: E731
        handlers[mode] = {
            "nearby": get_op("nearby"),
            "store": get_op("store"),
            "search": get_op("search"),
        }
    if Mode.DIRECT in handlers:
        direct = handlers[Mode.DIRECT]
        if direct["nearby"] is None:
            direct["nearby"] = _legacy_nearby_handler(stock)
        if direct["store"] is None:
            direct["store"] = _legacy_store_handler(stock)
        if direct["search"] is None:
            direct["search"] = _legacy_search_handler(stock)
    return handlers


def _run_nearby_handler(handler: Callable, latitude, longitude, limit, enrich):
    """Call a nearby handler; normalize ``(stores, warnings)`` tuples."""
    kwargs: dict[str, Any] = {}
    if _accepts(handler, "limit"):
        kwargs["limit"] = limit
    if _accepts(handler, "enrich"):
        kwargs["enrich"] = enrich
    result = handler(latitude, longitude, **kwargs)
    if isinstance(result, tuple):  # nearby_with_warnings-style hooks
        stores, warnings = result
        stores = list(stores or [])
        if limit is not None:
            stores = sorted(
                stores,
                key=lambda s: s.get("distance_m")
                if isinstance(s.get("distance_m"), (int, float))
                else float("inf"),
            )[:limit]
        return stores, list(warnings or [])
    return list(result or []), []


def _flatten_products(stores: list[dict]) -> list[dict]:
    products: list[dict] = []
    for store in stores or []:
        for category in store.get("categories") or []:
            for subcategory in category.get("subcategories") or []:
                products.extend(subcategory.get("products") or [])
    return products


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
    catalog_module: Any | None = None
    mode_handlers: dict[Mode, dict[str, Callable | None]] | None = None

    # -- mode contract ---------------------------------------------------

    def _resolved_mode_handlers(self) -> dict[Mode, dict[str, Callable | None]]:
        if self.mode_handlers is not None:
            return self.mode_handlers
        return _normalize_mode_handlers(self.stock)

    @property
    def modes(self) -> tuple[Mode, ...]:
        """Declared modes, in resolver priority order."""
        handlers = self._resolved_mode_handlers()
        return tuple(mode for mode in MODE_ORDER if mode in handlers)

    def mode_available(self, mode: Mode) -> bool:
        """True when ``mode`` is declared and usable right now.

        Direct needs only its declaration; login additionally needs
        ``has_login_credentials()`` and proxy ``proxy_available()``
        when the stock module defines those hooks (no hook = assumed
        available).
        """
        try:
            mode = Mode(mode)
        except (TypeError, ValueError):
            return False
        if mode not in self._resolved_mode_handlers():
            return False
        if mode is Mode.DIRECT:
            return True
        hook_name = (
            "has_login_credentials" if mode is Mode.LOGIN else "proxy_available"
        )
        hook = getattr(self.stock, hook_name, None)
        if callable(hook):
            return bool(hook())
        return True

    def credential_status(self) -> dict | None:
        """Forward to the stock module's optional ``credential_status`` hook.

        Returns ``None`` when the stock module defines no such hook
        (legacy/single-mode adapters and test fakes), so generic
        consumers such as ``doctor`` can skip the adapter's offline
        credential check instead of crashing.
        """
        hook = getattr(self.stock, "credential_status", None)
        if callable(hook):
            return hook()
        return None

    def _with_mode_fallback(self, attempt: Callable) -> Any:
        """Run ``attempt(mode, handlers)`` for the first mode that works.

        Modes are tried in ``MODE_ORDER``; only ``AuthMissingError`` /
        ``AuthExpiredError`` fall through to the next mode.  When no
        mode succeeds, the last ``AuthExpiredError`` wins, else the
        last ``AuthMissingError``, else a synthesized
        ``AuthMissingError`` (nothing declared/available for the op).
        """
        handlers_by_mode = self._resolved_mode_handlers()
        last_expired: AuthExpiredError | None = None
        last_missing: AuthMissingError | None = None
        for mode in MODE_ORDER:
            if mode not in handlers_by_mode:
                continue
            if not self.mode_available(mode):
                continue
            try:
                return attempt(mode, handlers_by_mode[mode])
            except _ModeUnavailable:
                continue
            except AuthExpiredError as exc:
                last_expired = exc
            except AuthMissingError as exc:
                last_missing = exc
        if last_expired is not None:
            raise last_expired
        if last_missing is not None:
            raise last_missing
        raise AuthMissingError(
            f"{self.chain}: no available mode for this operation "
            "(mode not declared, or credentials missing)"
        )

    # -- stock queries -------------------------------------------------

    def nearby(
        self,
        latitude: float,
        longitude: float,
        limit: int | None = None,
        enrich: bool = True,
    ) -> tuple[list[dict], list[str]]:
        """Return ``(stores, warnings)``; raises :class:`AdapterError`.

        ``limit`` is forwarded to the stock query so adapters can
        slice to the nearest stores *before* per-store enrichment
        (address/price lookups), instead of enriching everything and
        discarding most of it.  ``enrich=False`` asks for bare
        summaries (no optional enrichment) so the caller can merge
        across chains, slice to the global limit, and enrich only the
        winners via :meth:`enrich_stores`.
        """
        def attempt(mode: Mode, handlers: dict[str, Callable | None]):
            handler = handlers.get("nearby")
            if handler is None:
                raise _ModeUnavailable
            return _run_nearby_handler(handler, latitude, longitude, limit, enrich)

        return self._with_mode_fallback(attempt)

    def enrich_stores(
        self,
        stores: list[dict],
        latitude: float | None = None,
        longitude: float | None = None,
    ) -> None:
        """Fill optional address/price fields on fetched summaries.

        Delegates to the stock module's ``enrich_stores`` hook when
        present; otherwise falls back to the catalog's product-level
        ``enrich_products``.  Adapters with neither are a no-op (their
        summaries are already complete).  Fail-soft is the hook's
        responsibility (real adapters never raise from enrichment).
        """
        if not stores:
            return
        hook = getattr(self.stock, "enrich_stores", None)
        if callable(hook):
            try:
                params = inspect.signature(hook).parameters
                positional = [
                    p for p in params.values()
                    if p.kind in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                ]
                variadic = any(
                    p.kind is inspect.Parameter.VAR_POSITIONAL
                    for p in params.values()
                )
            except (TypeError, ValueError):  # pragma: no cover - defensive
                positional, variadic = [None, None, None], True  # type: ignore[assignment]
            if variadic or len(positional) >= 3:
                hook(stores, latitude, longitude)
            elif len(positional) == 2:
                hook(stores, latitude)
            else:
                hook(stores)
            return
        catalog = self.catalog
        enrich_products = getattr(catalog, "enrich_products", None) if catalog else None
        if callable(enrich_products):
            products = _flatten_products(stores)
            if products:
                enrich_products(products)

    def store_detail(
        self,
        store_id: str,
        latitude: float | None,
        longitude: float | None,
    ) -> tuple[dict | None, list[str]]:
        """Return ``(store, warnings)``; raises :class:`AdapterError`."""
        warnings: list[str] = []

        # Without caller coordinates, resolve them from the catalog
        # directory first (e.g. a FamilyMart ``pkeynew`` id carries
        # coordinates in the catalog): this runs before any
        # ``store_with_warnings`` hook so hook-based chains benefit
        # too.  A catalog miss/failure leaves the coordinates as-is
        # for the default-coordinates / hook / missing-coordinates
        # handling downstream.
        if latitude is None or longitude is None:
            try:
                catalog_hit = self.catalog_get_store(store_id)
            except Exception:
                catalog_hit = None
            if (
                isinstance(catalog_hit, dict)
                and catalog_hit.get("latitude") is not None
                and catalog_hit.get("longitude") is not None
            ):
                latitude = catalog_hit["latitude"]
                longitude = catalog_hit["longitude"]
                warnings.append(
                    f"{self.display_name}: using catalog coordinates for store lookup"
                )

        # Default/missing-coordinates handling runs once, before the
        # first plain (store_stock-shaped) handler -- but not before
        # a legacy ``store_with_warnings`` hook, which historically
        # received possibly-None coordinates and defaulted itself.
        plain_state: dict[str, Any] = {}

        def attempt(mode: Mode, handlers: dict[str, Callable | None]):
            handler = handlers.get("store")
            if handler is None:
                raise _ModeUnavailable
            if getattr(handler, "_duskdeal_store_hook_style", False):
                latitude_eff, longitude_eff = latitude, longitude
                coord_warnings: list[str] = []
            else:
                if "latitude" not in plain_state:
                    latitude_eff, longitude_eff = latitude, longitude
                    coord_warnings = []
                    if latitude_eff is None or longitude_eff is None:
                        if self.default_coordinates is not None:
                            latitude_eff, longitude_eff = self.default_coordinates
                            coord_warnings.append(
                                f"{self.display_name}: using default coordinates "
                                "for store lookup"
                            )
                        elif self.requires_coordinates:
                            raise MissingCoordinatesError(
                                f"{self.chain} store lookup needs --lat and --lng "
                                "near the store"
                            )
                    plain_state["latitude"] = latitude_eff
                    plain_state["longitude"] = longitude_eff
                    plain_state["warnings"] = coord_warnings
                latitude_eff = plain_state["latitude"]
                longitude_eff = plain_state["longitude"]
                coord_warnings = plain_state["warnings"]
            result = handler(store_id, latitude_eff, longitude_eff)
            if isinstance(result, tuple):  # store_with_warnings-style hooks
                store, hook_warnings = result
                return store, [*warnings, *coord_warnings, *list(hook_warnings or [])]
            return result, [*warnings, *coord_warnings]

        return self._with_mode_fallback(attempt)

    def search(
        self,
        keyword: str,
        latitude: float,
        longitude: float,
        limit: int | None = None,
    ) -> list[dict]:
        """Keyword search over stores (warnings dropped; see
        :meth:`search_with_warnings`)."""
        stores, _warnings = self.search_with_warnings(
            keyword, latitude, longitude, limit=limit
        )
        return stores

    def search_with_warnings(
        self,
        keyword: str,
        latitude: float,
        longitude: float,
        limit: int | None = None,
    ) -> tuple[list[dict], list[str]]:
        """Keyword search returning ``(stores, warnings)``.

        ``limit`` is forwarded to search hooks so they can slice hits
        by distance before merging/enriching stock.  The default path
        fetches unenriched summaries, filters by keyword, slices to
        ``limit``, and enriches only the survivors.
        """
        def attempt(mode: Mode, handlers: dict[str, Callable | None]):
            hook = handlers.get("search")
            if hook is not None:
                kwargs = {"limit": limit} if _accepts(hook, "limit") else {}
                result = hook(keyword, latitude, longitude, **kwargs)
                if result is not _NO_SEARCH_HANDLER:
                    if isinstance(result, tuple):  # (stores, warnings) hooks
                        stores, warnings = result
                        return list(stores or []), list(warnings or [])
                    return list(result or []), list(
                        getattr(result, "warnings", []) or []
                    )
                # Legacy direct handler reported no search hook:
                # fall through to nearby filtering with this mode.

            nearby_handler = handlers.get("nearby")
            if nearby_handler is None:
                raise _ModeUnavailable
            keyword_lower = keyword.lower()
            result = []
            nearby_stores, _nearby_warnings = _run_nearby_handler(
                nearby_handler, latitude, longitude, limit=None, enrich=False
            )
            for store in nearby_stores:
                name = store.get("name") or ""
                address = store.get("address") or ""
                if keyword_lower in name.lower() or keyword_lower in address.lower():
                    result.append(store)
            result.sort(
                key=lambda s: s.get("distance_m")
                if isinstance(s.get("distance_m"), (int, float))
                else float("inf")
            )
            if limit is not None:
                result = result[:limit]
            self.enrich_stores(result, latitude, longitude)
            return result, []

        return self._with_mode_fallback(attempt)

    # -- catalog (implemented online in the adapter's catalog.py)--------

    @property
    def catalog(self) -> Any | None:
        """The adapter's catalog module(-like object), if any."""
        if self.catalog_module is not None:
            return self.catalog_module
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
        mode_handlers=_normalize_mode_handlers(stock),
    )
