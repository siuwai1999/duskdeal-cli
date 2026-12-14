"""Adapter registry tests: cli/catalog must not need edits per chain.

A fake adapter module is registered at runtime (no files added under
``adapters/``) and must immediately work end-to-end through the
``nearby`` / ``store`` / ``search`` CLI commands and the generic
``catalog`` lookups.  That is the property the registry exists for.
"""

from __future__ import annotations

import json
import types

import pytest

from adapters import registry
from adapters.base import AdapterError
from catalog import products as catalog_products
from catalog import stores as catalog_stores
from cli.main import main


class FakeChainError(AdapterError):
    pass


FAKE_STORE = {
    "chain": "fake-tw",
    "store_id": "F001",
    "name": "Fake Taipei Store",
    "address": "台北市信義區",
    "latitude": 25.033,
    "longitude": 121.565,
    "distance_m": 10.0,
    "discount_rate": 0.7,
    "total_qty": 2,
    "categories": [],
    "stock_source": "live",
}

FAKE_CATALOG_STORE = {
    "store_id": "F001", "name": "Fake Taipei Store",
    "address": "台北市信義區", "latitude": 25.033, "longitude": 121.565,
    "chain": "fake-tw",
}


def make_fake_stock_module():
    """Module-like stock object following the adapters.base contract.

    The fake catalog lives in its own ``catalog`` namespace object,
    mirroring a real adapter's ``catalog.py`` module (online lookups
    implemented as plain functions).
    """
    module = types.SimpleNamespace()
    module.CHAIN = "fake-tw"
    module.DISPLAY_NAME = "Fake"
    module.FakeChainError = FakeChainError

    def nearby_stock(latitude, longitude, **kwargs):
        if latitude == 0 and longitude == 0:
            raise FakeChainError("fake upstream down")
        return [dict(FAKE_STORE)]

    def store_stock(store_id, latitude, longitude, **kwargs):
        if store_id == FAKE_STORE["store_id"]:
            return dict(FAKE_STORE)
        return None

    module.nearby_stock = nearby_stock
    module.store_stock = store_stock

    # Per-adapter online catalog, as in adapters/<chain>/catalog.py.
    def format_catalog_product(product):
        return {"id": product.get("id"), "name": product.get("title"),
                "price": product.get("price")}

    module.catalog = types.SimpleNamespace(
        list_stores=lambda: [dict(FAKE_CATALOG_STORE)],
        search_stores=lambda keyword: (
            [dict(FAKE_CATALOG_STORE)] if keyword.lower() in "fake taipei store" else []
        ),
        get_store=lambda store_id: (
            dict(FAKE_CATALOG_STORE) if store_id == "F001" else None
        ),
        lookup_product=lambda name: (
            {"id": "P1", "name": "Fake Rice", "price": 30}
            if name == "Fake Rice" else None
        ),
        get_product_by_id=lambda product_id: (
            {"id": "P1", "name": "Fake Rice", "price": 30}
            if product_id == "P1" else None
        ),
        format_catalog_product=format_catalog_product,
    )
    return module


@pytest.fixture()
def fake_adapter():
    registry.reset_registry()
    adapter = registry.register_module(make_fake_stock_module())
    yield adapter
    registry.reset_registry()


def test_registry_discovers_existing_chains():
    registry.reset_registry()
    assert registry.chain_ids() == ["family-mart-tw", "pxmart-tw", "seven-eleven-tw"]

    family = registry.get("family-mart-tw")
    assert family.requires_coordinates is True
    # Online catalogs live in the adapters as catalog.py modules.
    assert callable(family.catalog.search_stores)
    assert callable(family.catalog.lookup_product)
    assert callable(family.catalog.enrich_products)

    seven = registry.get("seven-eleven-tw")
    assert callable(seven.catalog.search_stores)
    assert callable(seven.catalog.lookup_product)
    assert callable(seven.catalog.enrich_products)
    assert seven.requires_coordinates is False
    assert seven.default_coordinates == (25.033, 121.565)


def test_fake_adapter_appears_in_cli_choices(fake_adapter, capsys):
    # nearby --chain fake-tw parses without any cli/ change.
    assert main(["nearby", "--chain", "fake-tw", "--lat", "25.033",
                 "--lng", "121.565", "--coordinates", "--pictures"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["stores"] == [FAKE_STORE]
    assert data["warnings"] == []


def test_fake_adapter_store_command(fake_adapter, capsys):
    assert main(["store", "fake-tw", "F001",
                 "--lat", "25.033", "--lng", "121.565", "--coordinates", "--pictures"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["store"] == FAKE_STORE
    assert data["query"] == {
        "chain": "fake-tw", "store_id": "F001", "lat": 25.033, "lng": 121.565,
    }

    # Unknown store -> store_not_found, exit 1.
    assert main(["store", "fake-tw", "NOPE",
                 "--lat", "25.033", "--lng", "121.565"]) == 1
    err = json.loads(capsys.readouterr().err)
    assert err["error"]["code"] == "store_not_found"


def test_fake_adapter_search_uses_default_nearby_filter(fake_adapter, capsys):
    assert main(["search", "fake", "--chain", "fake-tw",
                 "--lat", "25.033", "--lng", "121.565", "--coordinates", "--pictures"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["stores"] == [FAKE_STORE]

    # Keyword matching nothing -> empty success, not an error.
    assert main(["search", "zzz-no-match", "--chain", "fake-tw"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["stores"] == []


def test_nearby_all_limit_applies_after_distance_sort(capsys):
    """--chain all --limit N must return the N nearest overall, not
    the first chain's stores in concatenation order."""
    registry.reset_registry()
    registry._REGISTRY = {}  # isolate from auto-discovered real adapters

    def make_module(chain, distances):
        return types.SimpleNamespace(
            CHAIN=chain, DISPLAY_NAME=chain,
            nearby_stock=lambda lat, lng, **kw: [
                {"chain": chain, "store_id": f"{chain}-{d}", "name": chain,
                 "distance_m": float(d), "total_qty": 0, "categories": []}
                for d in distances
            ],
            store_stock=lambda *a, **kw: None,
        )

    registry.register_module(make_module("aaa-tw", [50, 10]))
    registry.register_module(make_module("bbb-tw", [5, 100]))
    try:
        assert main([
            "nearby", "--chain", "all", "--lat", "25.033", "--lng", "121.565",
            "--limit", "2",
        ]) == 0
        data = json.loads(capsys.readouterr().out)
        assert [s["store_id"] for s in data["stores"]] == ["bbb-tw-5", "aaa-tw-10"]
    finally:
        registry.reset_registry()


def test_nearby_all_chains_failed_exits_2(fake_adapter, monkeypatch, capsys):
    """Single-chain upstream failure must be distinguishable from
    'no stock': exit 2, error JSON on stderr, nothing on stdout."""
    assert main([
        "nearby", "--chain", "fake-tw", "--lat", "0", "--lng", "0",
    ]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)
    assert err["error"]["code"] == "upstream_error"
    assert "Fake" in err["error"]["message"]


def test_search_all_chains_failed_exits_2(fake_adapter, capsys):
    assert main([
        "search", "fake", "--chain", "fake-tw", "--lat", "0", "--lng", "0",
    ]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == "upstream_error"


def test_nearby_limit_zero_skips_upstream(fake_adapter, monkeypatch, capsys):
    def boom(*a, **kw):
        raise AssertionError("upstream must not be called for --limit 0")

    monkeypatch.setattr(
        fake_adapter.stock, "nearby_stock", boom
    )
    assert main([
        "nearby", "--chain", "fake-tw", "--lat", "25.033", "--lng", "121.565",
        "--limit", "0",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["stores"] == []


def test_negative_limit_rejected_by_argparse(fake_adapter):
    with pytest.raises(SystemExit) as excinfo:
        main([
            "nearby", "--chain", "fake-tw", "--lat", "25.033", "--lng", "121.565",
            "--limit", "-1",
        ])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        main(["search", "fake", "--chain", "fake-tw", "--limit", "-1"])
    assert excinfo.value.code == 2


def test_nearby_partial_failure_stays_success_with_warning(capsys):
    """One chain down + one up: exit 0, success JSON carries the
    failure as a warning and nothing is written to stderr."""
    registry.reset_registry()
    registry._REGISTRY = {}  # isolate from auto-discovered real adapters
    try:
        failing = make_fake_stock_module()
        ok = types.SimpleNamespace(
            CHAIN="ok-tw", DISPLAY_NAME="Ok",
            nearby_stock=lambda lat, lng, **kw: [{
                "chain": "ok-tw", "store_id": "OK1", "name": "OK Store",
                "distance_m": 1.0, "total_qty": 0, "categories": [],
            }],
            store_stock=lambda *a, **kw: None,
        )
        registry.register_module(failing)
        registry.register_module(ok)
        assert main(["nearby", "--chain", "all",
                     "--lat", "0", "--lng", "0"]) == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert [s["store_id"] for s in data["stores"]] == ["OK1"]
        assert data["warnings"] == ["Fake error: fake upstream down"]
        assert captured.err == ""
    finally:
        registry.reset_registry()


def test_catalog_delegates_to_adapter_catalog(fake_adapter):
    stores = catalog_stores.search("fake-tw", "fake")
    assert stores == [FAKE_CATALOG_STORE]
    assert catalog_stores.list_all("fake-tw") == [FAKE_CATALOG_STORE]
    assert catalog_stores.get_store("fake-tw", "F001") == FAKE_CATALOG_STORE
    assert catalog_stores.get_store("fake-tw", "NOPE") is None

    assert catalog_products.lookup("fake-tw", "Fake Rice") == {
        "id": "P1", "name": "Fake Rice", "price": 30,
    }
    assert catalog_products.get_product_by_id("fake-tw", "P1") == {
        "id": "P1", "name": "Fake Rice", "price": 30,
    }
    assert catalog_products.lookup("fake-tw", "nope") is None


def test_unknown_chain_catalog_is_empty_not_error(fake_adapter):
    assert catalog_stores.search("no-such-chain", "x") == []
    assert catalog_products.lookup("no-such-chain", "x") is None


def test_seven_eleven_no_static_fallback_without_credentials(monkeypatch):
    """Without live credentials the adapter must fail loudly -- the
    static catalog fallback was removed (everything goes online)."""
    from adapters.seven_eleven_tw import stock as seven_stock

    monkeypatch.setattr(seven_stock, "has_live_credentials", lambda: False)
    with pytest.raises(seven_stock.SevenElevenError, match="credentials not configured"):
        seven_stock.nearby_stock(25.033, 121.565)
    with pytest.raises(seven_stock.SevenElevenError, match="credentials not configured"):
        seven_stock.store_stock("254878", 25.033, 121.565)


def test_seven_eleven_store_with_warnings_defaults_coordinates(monkeypatch):
    from adapters.seven_eleven_tw import stock as seven_stock

    seen = {}

    def fake_store_stock(store_id, lat, lng, **kwargs):
        seen["lat"], seen["lng"] = lat, lng
        return {"store_id": store_id, "stock_source": "live"}

    monkeypatch.setattr(seven_stock, "store_stock", fake_store_stock)
    store, warnings = seven_stock.store_with_warnings("254878", None, None)
    assert store["store_id"] == "254878"
    assert (seen["lat"], seen["lng"]) == seven_stock.DEFAULT_COORDINATES
    assert any("default Taipei coordinates" in w for w in warnings)


def test_seven_eleven_stores_by_keyword_uses_official_api(monkeypatch):
    from adapters.seven_eleven_tw import stock as seven_stock

    monkeypatch.setattr(seven_stock, "has_live_credentials", lambda: True)
    captured = {}

    def fake_post_live(path, body, http, timeout, params=None):
        captured["path"], captured["params"] = path, params
        return {"element": [{
            "StoreNo": "262400", "StoreName": "鹽埕", "Address": "高雄市鹽埕區大仁路137號",
            "Latitude": 22.62598, "Longitude": 120.283281,
        }]}

    monkeypatch.setattr(seven_stock, "_post_live", fake_post_live)
    stores = seven_stock.stores_by_keyword("鹽埕")
    assert captured["path"] == "Master/FrontendStore/GetStoreByAddress"
    assert captured["params"] == {"keyword": "鹽埕"}
    assert stores == [{
        "store_id": "262400", "name": "鹽埕", "address": "高雄市鹽埕區大仁路137號",
        "latitude": 22.62598, "longitude": 120.283281,
        "chain": "seven-eleven-tw",
    }]
