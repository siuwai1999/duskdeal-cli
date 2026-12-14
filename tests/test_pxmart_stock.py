"""Tests for the PX Mart adapter, using a fake HTTP session.

Fixture payloads are synthetic and trimmed from the shape captured
from the official app endpoint; they contain no account data.
"""

import json

import pytest
import requests

from adapters import registry
from adapters.base import AdapterError, adapter_from_module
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
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(
                f"{self.status_code} error", response=self
            )

    def json(self):
        return self._payload


class FakeSession:
    """Capture the single nationwide GET and replay a fixed payload."""

    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.get_calls = []
        self.post_calls = []

    def get(self, url, headers=None, timeout=None, **kwargs):
        self.get_calls.append((url, headers, timeout))
        return FakeResponse(self.payload, status_code=self.status_code)

    def post(self, url, json=None, params=None, headers=None, timeout=None, **kwargs):
        self.post_calls.append((url, json, params, headers, timeout))
        return FakeResponse(self.payload, status_code=self.status_code)


class BadJsonResponse:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        raise ValueError("not json")


class BadJsonSession:
    def get(self, url, headers=None, timeout=None, **kwargs):
        return BadJsonResponse()

    def post(self, url, **kwargs):
        return BadJsonResponse()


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


def _without_updated_at(store):
    return {k: v for k, v in store.items() if k != "updated_at"}


def test_proxy_and_login_handlers_normalize_same_payload(token_env, monkeypatch):
    monkeypatch.setenv("DUSKDEAL_PXMART_PROXY_URL", "https://worker.example")
    monkeypatch.setenv("DUSKDEAL_PROXY_KEY", "proxy-secret")
    login_handlers = pxmart_stock.MODE_HANDLERS["login"]
    proxy_handlers = pxmart_stock.MODE_HANDLERS["proxy"]

    login_session = FakeSession(PAYLOAD)
    proxy_session = FakeSession(PAYLOAD)
    login_stores = login_handlers["nearby"](_LAT, _LNG, session=login_session)
    proxy_stores = proxy_handlers["nearby"](_LAT, _LNG, session=proxy_session)

    assert proxy_session.get_calls[0][0] == (
        "https://worker.example/proxy/pxmart/store"
    )
    proxy_headers = proxy_session.get_calls[0][1]
    assert proxy_headers["X-Duskdeal-Proxy-Key"] == "proxy-secret"
    assert "token" not in proxy_headers

    assert [_without_updated_at(s) for s in proxy_stores] == [
        _without_updated_at(s) for s in login_stores
    ]
    assert proxy_stores[0]["total_qty"] == 9

    # goodsStock=null keeps unknown-stock semantics in both modes.
    login_store = login_handlers["store"]("077700", _LAT, _LNG, session=FakeSession(PAYLOAD))
    proxy_store = proxy_handlers["store"]("077700", _LAT, _LNG, session=FakeSession(PAYLOAD))
    assert login_store["total_qty"] is None
    assert proxy_store["total_qty"] is None
    assert _without_updated_at(proxy_store) == _without_updated_at(login_store)


def test_login_auth_expired_falls_back_to_proxy_via_adapter(token_env, monkeypatch):
    monkeypatch.setenv("DUSKDEAL_PXMART_PROXY_URL", "https://worker.example")
    monkeypatch.setattr(
        pxmart_stock,
        "http_client",
        lambda session=None: FakeSession(
            {"code": 401, "message": "查無會員資料，請重新登入", "result": None}
        ),
    )
    proxy_calls = []

    def fake_proxy_get_json(url, timeout=20, session=None):
        proxy_calls.append(url)
        return PAYLOAD

    monkeypatch.setattr(pxmart_stock, "proxy_get_json", fake_proxy_get_json)
    adapter = adapter_from_module(pxmart_stock)
    stores, warnings = adapter.nearby(_LAT, _LNG)

    assert proxy_calls == ["https://worker.example/proxy/pxmart/store"]
    assert [s["store_id"] for s in stores] == ["011600"]
    assert stores[0]["total_qty"] == 9
    assert warnings == []


def test_non_auth_upstream_error_does_not_call_proxy(token_env, monkeypatch):
    monkeypatch.setenv("DUSKDEAL_PXMART_PROXY_URL", "https://worker.example")
    monkeypatch.setattr(
        pxmart_stock,
        "http_client",
        lambda session=None: FakeSession(
            {"code": 500, "message": "server exploded", "result": None}
        ),
    )
    proxy_calls = []
    monkeypatch.setattr(
        pxmart_stock,
        "proxy_get_json",
        lambda url, timeout=20, session=None: proxy_calls.append(url) or PAYLOAD,
    )
    adapter = adapter_from_module(pxmart_stock)
    with pytest.raises(PxMartError, match="server exploded") as excinfo:
        adapter.nearby(_LAT, _LNG)
    assert not isinstance(excinfo.value, pxmart_stock.PxMartAuthExpired)
    assert proxy_calls == []


def test_proxy_worker_401_mentions_proxy_key_env(monkeypatch):
    from adapters.proxy_client import (
        DEFAULT_PROXY_KEY,
        proxy_get_json,
        proxy_headers,
    )

    monkeypatch.setenv("DUSKDEAL_PROXY_KEY", "proxy-secret")
    assert proxy_headers() == {"X-Duskdeal-Proxy-Key": "proxy-secret"}
    # No env -> bundled default key is sent.
    monkeypatch.delenv("DUSKDEAL_PROXY_KEY", raising=False)
    assert DEFAULT_PROXY_KEY
    assert proxy_headers() == {"X-Duskdeal-Proxy-Key": DEFAULT_PROXY_KEY}
    # Empty env is the explicit opt-out: no key header.
    monkeypatch.setenv("DUSKDEAL_PROXY_KEY", "")
    assert proxy_headers() == {}

    session = FakeSession({"error": "unauthorized"}, status_code=401)
    with pytest.raises(AdapterError, match="DUSKDEAL_PROXY_KEY"):
        proxy_get_json("https://worker.example/proxy/pxmart/store", session=session)


def test_proxy_client_non_json_and_5xx_are_adapter_errors():
    from adapters.proxy_client import proxy_get_json, proxy_post_json

    with pytest.raises(AdapterError):
        proxy_get_json("https://worker.example/proxy/pxmart/store", session=BadJsonSession())
    with pytest.raises(AdapterError, match="500"):
        proxy_post_json(
            "https://worker.example/proxy/711/GetNearbyStoreList",
            {"keyword": "x"},
            session=FakeSession({"error": "boom"}, status_code=500),
        )


def test_auth_error_classes_and_mode_predicates(monkeypatch, tmp_path):
    from adapters.base import AuthExpiredError, AuthMissingError

    assert issubclass(pxmart_stock.PxMartAuthMissing, PxMartError)
    assert issubclass(pxmart_stock.PxMartAuthMissing, AuthMissingError)
    assert issubclass(pxmart_stock.PxMartAuthExpired, PxMartError)
    assert issubclass(pxmart_stock.PxMartAuthExpired, AuthExpiredError)

    monkeypatch.delenv("DUSKDEAL_PXMART_TOKEN", raising=False)
    monkeypatch.setenv("DUSKDEAL_PXMART_TOKEN_FILE", str(tmp_path / "none.env"))
    monkeypatch.chdir(tmp_path)
    assert pxmart_stock._find_token() is None
    assert pxmart_stock.has_login_credentials() is False

    monkeypatch.setenv("DUSKDEAL_PXMART_TOKEN", _TOKEN)
    assert pxmart_stock._find_token() == _TOKEN
    assert pxmart_stock.has_login_credentials() is True

    monkeypatch.delenv("DUSKDEAL_PXMART_PROXY_URL", raising=False)
    monkeypatch.setattr(pxmart_stock, "PX_MART_PROXY_URL", "")
    assert pxmart_stock.proxy_available() is False
    # Bundled default applies with no env present.
    monkeypatch.setattr(pxmart_stock, "PX_MART_PROXY_URL", "https://bundled.example")
    assert pxmart_stock.proxy_available() is True
    assert pxmart_stock._proxy_url() == "https://bundled.example"
    # Env overrides bundled; empty env is the explicit opt-out.
    monkeypatch.setenv("DUSKDEAL_PXMART_PROXY_URL", "https://worker.example")
    assert pxmart_stock.proxy_available() is True
    assert pxmart_stock._proxy_url() == "https://worker.example"
    monkeypatch.setenv("DUSKDEAL_PXMART_PROXY_URL", "")
    assert pxmart_stock._proxy_url() == ""
    assert pxmart_stock.proxy_available() is False
