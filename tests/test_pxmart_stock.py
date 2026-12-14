"""Tests for the PX Mart adapter, using a fake HTTP session.

Fixture payloads are synthetic and trimmed from the shape captured
from the official app endpoint; they contain no account data.
"""

import json

import pytest

from adapters import registry
from adapters.pxmart_tw import catalog as pxmart_catalog
from adapters.pxmart_tw import stock as pxmart_stock
from adapters.pxmart_tw.stock import PxMartError, nearby_stock, store_stock

_TOKEN = "test-app-token"

PAYLOAD = {
    "code": 0,
    "message": "success",
    "result": {
        "likeStore": None,
        "store": [
            {
                "storeName": "基隆精一",
                "telZno": "02",
                "telNo": "24282316",
                "address": "基隆市仁愛區精一路15號1樓",
                "worktime": "08:00-23:00",
                "mapX": 25.12647,
                "mapY": 121.74146,
                "storeCity": "基隆市",
                "storeNo": "011600",
                "goodsStockCount": {
                    "fruit": 0, "fish": 0, "meat": 4, "bread": 4,
                    "vegetable": 1, "preparedFood": 0,
                },
                "goodsStock": {
                    "fruit": None,
                    "fish": None,
                    "meat": [
                        {"itemName": "豬梅花炒肉絲", "quantity": 3},
                        {"itemName": "澳洲牛肩里肌牛排", "quantity": 1},
                    ],
                    "bread": [{"itemName": "黑糖涼糕", "quantity": 4}],
                    "vegetable": [{"itemName": "方便煮雪裡紅", "quantity": 1}],
                    "preparedFood": None,
                },
            },
            {
                "storeName": "大安延吉",
                "telZno": "02",
                "telNo": "27000000",
                "address": "臺北市大安區延吉街1號",
                "worktime": "07:30-22:30",
                "mapX": 25.044183,
                "mapY": 121.554306,
                "storeCity": "臺北市",
                "storeNo": "025700",
                "goodsStockCount": {
                    "fruit": 0, "fish": 0, "meat": 0, "bread": 0,
                    "vegetable": 0, "preparedFood": 0,
                },
                "goodsStock": {
                    "fruit": None, "fish": None, "meat": None,
                    "bread": None, "vegetable": None, "preparedFood": None,
                },
            },
            {
                "storeName": "高雄鹽埕",
                "telZno": "07",
                "telNo": "5210000",
                "address": "高雄市鹽埕區大仁路137號",
                "worktime": "08:00-23:00",
                "mapX": 22.62598,
                "mapY": 120.283281,
                "storeCity": "高雄市",
                "storeNo": "077700",
                "goodsStockCount": None,
                "goodsStock": None,
            },
        ],
    },
}

# Reference point next to 基隆精一 (011600).
_LAT, _LNG = 25.13, 121.74


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeSession:
    """Capture the single nationwide GET and replay a fixed payload."""

    def __init__(self, payload):
        self.payload = payload
        self.get_calls = []

    def get(self, url, headers=None, timeout=None, **kwargs):
        self.get_calls.append((url, headers, timeout))
        return FakeResponse(self.payload)


@pytest.fixture()
def token_env(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_PXMART_TOKEN", _TOKEN)


def test_nearby_stock_normalizes_sorts_and_filters(token_env):
    session = FakeSession(PAYLOAD)
    stores = nearby_stock(_LAT, _LNG, session=session)

    assert len(session.get_calls) == 1
    url, headers, _timeout = session.get_calls[0]
    assert url == pxmart_stock.API_URL
    assert headers["token"] == _TOKEN
    assert headers["User-Agent"].startswith("PxPay/")

    # Only the stocked store is returned; the zero-stock dict store
    # and the null-stock store are both filtered from nearby.
    assert [s["store_id"] for s in stores] == ["011600"]
    store = stores[0]
    assert store["chain"] == "pxmart-tw"
    assert store["name"] == "基隆精一"
    # mapX is latitude / mapY longitude upstream.
    assert store["latitude"] == 25.12647
    assert store["longitude"] == 121.74146
    assert isinstance(store["distance_m"], float) and store["distance_m"] < 1000
    assert store["stock_source"] == "live"
    assert store["discount_rate"] is None
    assert store["updated_at"] is not None
    assert store["total_qty"] == 9

    categories = {c["code"]: c for c in store["categories"]}
    assert set(categories) == {"meat", "bread", "vegetable"}
    meat = categories["meat"]
    assert meat["qty"] == 4
    assert meat["subcategories"][0]["products"] == [
        {"code": None, "name": "豬梅花炒肉絲", "qty": 3,
         "price": None, "discounted_price": None, "picture_url": None},
        {"code": None, "name": "澳洲牛肩里肌牛排", "qty": 1,
         "price": None, "discounted_price": None, "picture_url": None},
    ]


def test_nearby_stock_limit_and_off_hours_empty(token_env):
    session = FakeSession(PAYLOAD)
    assert nearby_stock(_LAT, _LNG, session=session, limit=0) == []

    off_hours = {
        "code": 0,
        "message": "success",
        "result": {"store": [
            {**s, "goodsStock": None, "goodsStockCount": None}
            for s in PAYLOAD["result"]["store"]
        ]},
    }
    assert nearby_stock(_LAT, _LNG, session=FakeSession(off_hours)) == []


def test_missing_token_raises_before_network(monkeypatch, tmp_path):
    monkeypatch.delenv("DUSKDEAL_PXMART_TOKEN", raising=False)
    monkeypatch.setenv("DUSKDEAL_PXMART_TOKEN_FILE", str(tmp_path / "none.env"))
    monkeypatch.chdir(tmp_path)
    session = FakeSession(PAYLOAD)
    with pytest.raises(PxMartError, match="DUSKDEAL_PXMART_TOKEN"):
        nearby_stock(_LAT, _LNG, session=session)
    assert session.get_calls == []


def test_upstream_auth_error_is_adapter_error(token_env):
    session = FakeSession({"code": 401, "message": "尚未登入", "result": None})
    with pytest.raises(PxMartError, match="尚未登入"):
        nearby_stock(_LAT, _LNG, session=session)


def test_store_stock_zero_and_null_semantics(token_env):
    session = FakeSession(PAYLOAD)

    zero = store_stock("025700", _LAT, _LNG, session=session)
    assert zero["total_qty"] == 0
    assert zero["categories"] == []
    assert zero["stock_source"] == "live"

    unknown_stock = store_stock("077700", _LAT, _LNG, session=session)
    assert unknown_stock["name"] == "高雄鹽埕"
    assert unknown_stock["total_qty"] is None
    assert unknown_stock["categories"] == []
    assert unknown_stock["stock_source"] is None
    assert unknown_stock["updated_at"] is None

    assert store_stock("000000", _LAT, _LNG, session=session) is None


def test_search_stores_keeps_live_and_null_fields(token_env):
    session = FakeSession(PAYLOAD)
    hits = pxmart_stock.search_stores("基隆", _LAT, _LNG, session=session)
    assert [h["store_id"] for h in hits] == ["011600"]
    assert hits[0]["total_qty"] == 9
    # Search hits use the other chains' directory-first key order.
    assert list(hits[0].keys()) == [
        "store_id", "name", "address", "latitude", "longitude", "chain",
        "distance_m", "total_qty", "categories", "discount_rate",
        "stock_source", "updated_at",
    ]

    hits = pxmart_stock.search_stores("鹽埕", _LAT, _LNG, session=session)
    assert [h["store_id"] for h in hits] == ["077700"]
    assert hits[0]["total_qty"] is None
    assert hits.warnings == []

    assert pxmart_stock.search_stores("不存在的店名", _LAT, _LNG, session=session) == []


def test_catalog_directory_fail_soft(token_env):
    session = FakeSession(PAYLOAD)
    stores = pxmart_catalog.list_stores(session=session)
    assert [s["store_id"] for s in stores] == ["011600", "025700", "077700"]
    assert stores[0]["latitude"] == 25.12647
    assert stores[0]["longitude"] == 121.74146
    assert stores[0]["chain"] == "pxmart-tw"
    assert "goodsStock" not in stores[0] and "total_qty" not in stores[0]

    assert [s["store_id"] for s in pxmart_catalog.search_stores("大安", session=session)] == ["025700"]
    assert pxmart_catalog.get_store("077700", session=session)["name"] == "高雄鹽埕"
    assert pxmart_catalog.get_store("000000", session=session) is None

    # Upstream auth failure and missing token both fail soft.
    bad = FakeSession({"code": 401, "message": "授權已過期，請重新登入", "result": None})
    assert pxmart_catalog.list_stores(session=bad) == []
    assert pxmart_catalog.get_store("011600", session=bad) is None


def test_catalog_missing_token_fail_soft(monkeypatch, tmp_path):
    monkeypatch.delenv("DUSKDEAL_PXMART_TOKEN", raising=False)
    monkeypatch.setenv("DUSKDEAL_PXMART_TOKEN_FILE", str(tmp_path / "none.env"))
    monkeypatch.chdir(tmp_path)
    session = FakeSession(PAYLOAD)
    assert pxmart_catalog.list_stores(session=session) == []
    assert pxmart_catalog.search_stores("基隆", session=session) == []
    assert pxmart_catalog.get_store("011600", session=session) is None


def test_cli_nearby_and_store_without_cli_changes(token_env, monkeypatch, capsys):
    """Registry auto-discovery wires pxmart-tw into the generic CLI."""
    from cli.main import main

    monkeypatch.setattr(
        pxmart_stock, "http_client", lambda session=None: FakeSession(PAYLOAD)
    )
    registry.reset_registry()
    try:
        assert "pxmart-tw" in registry.chain_ids()
        assert main([
            "nearby", "--chain", "pxmart-tw",
            "--lat", str(_LAT), "--lng", str(_LNG),
        ]) == 0
        data = json.loads(capsys.readouterr().out)
        assert [s["store_id"] for s in data["stores"]] == ["011600"]
        assert data["stores"][0]["total_qty"] == 9
        assert data["warnings"] == []

        assert main([
            "store", "pxmart-tw", "077700",
            "--lat", "25.0", "--lng", "121.5",
        ]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["store"]["store_id"] == "077700"
        assert data["store"]["total_qty"] is None
        assert data["store"]["stock_source"] is None
    finally:
        registry.reset_registry()
