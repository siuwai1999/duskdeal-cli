"""7-ELEVEN adapter tests: direct OPENPOINT exchange flow, no CF Worker.

The live API is exercised through a fake HTTP session that records
every URL, so tests can prove requests go to
``lovefood.openpoint.com.tw`` (exchange/refresh + business APIs) and
never to Friendly-Cat's ``proxy.friendlycat.app`` worker.  There is
no static catalog: without live credentials the adapter raises
instead of falling back to a pre-generated store list.
"""

from __future__ import annotations

import base64
import json
import urllib.parse

import pytest
import requests

from adapters.base import AdapterError, AuthExpiredError, AuthMissingError, adapter_from_module
from adapters.seven_eleven_tw import auth, stock

_ENV_VARS = [
    "DUSKDEAL_711_MALL_KEY",
    "DUSKDEAL_711_MID",
    "DUSKDEAL_711_GID",
    "DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN",
    "DUSKDEAL_711_REFRESH_TOKEN",
    "DUSKDEAL_711_ACCESS_TOKEN",
    "DUSKDEAL_711_TOKEN_URL",
    "DUSKDEAL_711_PROXY_URL",
    "DUSKDEAL_PROXY_KEY",
    "SEVEN_ELEVEN_ACCESS_TOKEN",
    "SEVEN_ELEVEN_REFRESH_TOKEN",
    "UNIOPEN_MEMBER_TOKEN",
    "MALL_KEY",
    "MID",
    "GID",
]

@pytest.fixture(autouse=True)
def clean_credentials(monkeypatch, tmp_path):
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("DUSKDEAL_CREDENTIALS_FILE", raising=False)
    # Bundled data-proxy default exists; patch the single source (auth
    # constant) to empty for unit tests that assume no proxy.  Proxy-mode
    # tests opt in via DUSKDEAL_711_PROXY_URL; bundled/opt-out coverage
    # restores a non-empty constant explicitly.
    monkeypatch.setattr(auth, "SEVEN_ELEVEN_PROXY_URL", "", raising=False)
    # Isolate mall.env auto-loading from the developer's real files.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    auth.invalidate_cached_token()
    yield
    auth.invalidate_cached_token()


def set_credentials(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_MALL_KEY", "test-mall-key")
    monkeypatch.setenv("DUSKDEAL_711_MID", "member-1")
    monkeypatch.setenv("DUSKDEAL_711_GID", "group-1")


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    @property
    def ok(self):
        return 200 <= self.status_code < 300

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeHTTP:
    """Records calls; serves exchange/refresh/business posts.  GETs are
    only the price-feed enrichment, which fails soft on fake data."""

    def __init__(
        self,
        nearby_payload=None,
        detail_payload=None,
        detail_statuses=None,
        nearby_statuses=None,
        refresh_statuses=None,
        exchange_payload=None,
    ):
        self.posts = []  # (url, kwargs)
        self.gets = []  # (url, kwargs)
        self.exchange_count = 0
        self.refresh_count = 0
        self.broker_count = 0
        self.broker_status = 200
        self._nearby_payload = nearby_payload
        self._detail_payload = detail_payload
        self._detail_statuses = list(detail_statuses or [])
        self._nearby_statuses = list(nearby_statuses or [])
        self._refresh_statuses = list(refresh_statuses or [])
        self._exchange_payload = exchange_payload

    def post(self, url, params=None, json=None, data=None, headers=None, timeout=None):
        self.posts.append(
            (url, {"params": params, "json": json, "data": data, "headers": headers})
        )
        if "broker.example.com/token" in url:
            self.broker_count += 1
            if self.broker_status != 200:
                return FakeResponse(
                    {"error": "upstream down"}, status_code=self.broker_status
                )
            import time as _time

            return FakeResponse(
                {
                    "access_token": f"broker-access-{self.broker_count}",
                    "expires_at": int(_time.time()) + 600,
                    "token_type": "Bearer",
                }
            )
        if "auth/exchange" in url:
            self.exchange_count += 1
            assert (json or {}).get("UniopenMemberToken")
            if self._exchange_payload is not None:
                return FakeResponse(self._exchange_payload)
            return FakeResponse(
                {
                    "isSuccess": True,
                    "message": "success",
                    "element": {
                        "AccessToken": f"access-{self.exchange_count}",
                        "RefreshToken": f"refresh-{self.exchange_count}",
                    },
                }
            )
        if "auth/refresh" in url:
            self.refresh_count += 1
            assert (json or {}).get("RefreshToken")
            if self._refresh_statuses:
                return FakeResponse(
                    {"isSuccess": False, "message": "refresh expired"},
                    status_code=self._refresh_statuses.pop(0),
                )
            return FakeResponse(
                {
                    "isSuccess": True,
                    "message": "success",
                    "element": {
                        "AccessToken": f"access-r{self.refresh_count}",
                        "RefreshToken": f"refresh-r{self.refresh_count}",
                    },
                }
            )
        if "GetNearbyStoreList" in url:
            if self._nearby_statuses:
                return FakeResponse({}, status_code=self._nearby_statuses.pop(0))
            return FakeResponse(self._nearby_payload)
        if "GetStoreDetail" in url:
            if self._detail_statuses:
                return FakeResponse({}, status_code=self._detail_statuses.pop(0))
            return FakeResponse(self._detail_payload)
        raise AssertionError(f"unexpected POST {url}")

    def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        # No .content XML: price enrichment must fail soft to None prices.
        return FakeResponse("")

    @property
    def urls(self):
        return [url for url, _ in self.posts] + [url for url, _ in self.gets]

    def posts_to(self, fragment):
        return [kw for url, kw in self.posts if fragment in url]

    def assert_no_cf_worker(self):
        assert all("proxy.friendlycat.app" not in url for url in self.urls)


NEARBY_PAYLOAD = {
    "isSuccess": True,
    "element": {
        "StoreStockItemList": [
            {
                "StoreNo": "254878",
                "StoreName": "一零一",
                "Distance": 42,
                "RemainingQty": 3,  # authoritative store total
                "CategoryStockItems": [
                    {
                        "NodeID": 101,
                        "Name": "飯糰",
                        "RemainingQty": 2,
                        "ItemList": [
                            {"ItemName": "鮭魚飯糰", "RemainingQty": 2},
                            {"ItemName": "售完品", "RemainingQty": 0},
                        ],
                    }
                ],
            }
        ]
    },
}

DETAIL_PAYLOAD = {
    "isSuccess": True,
    "element": {
        "StoreStockItem": {
            "StoreNo": "254878",
            "StoreName": "一零一",
            "Distance": 42,
            "RemainingQty": 3,
            "CategoryStockItems": NEARBY_PAYLOAD["element"][
                "StoreStockItemList"
            ][0]["CategoryStockItems"],
        }
    },
}


def test_no_credentials_by_default():
    # Bundled mall key alone is not enough: per-user MID/GID are required.
    assert auth.get_mall_key()
    assert auth.get_credentials() is None
    assert auth.get_env_member_token() is None
    assert stock.has_live_credentials() is False
    assert stock.has_login_credentials() is False
    assert stock.proxy_available() is False
    with pytest.raises(AuthMissingError):
        auth.get_access_token(FakeHTTP())


def test_mid_v_decrypts_to_expected_payload(monkeypatch):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    monkeypatch.setattr(auth, "_taipei_timestamp", lambda: "2026/12/11 12:00:00")
    mid_v = auth._generate_mid_v("test-mall-key", "member-1", "group-1")

    encrypted = base64.urlsafe_b64decode(
        urllib.parse.unquote(mid_v) + "=" * (-len(mid_v) % 4)
    )
    key = b"test-mall-key".ljust(32, b"\x00")
    iv = b"test-mall-key".ljust(12, b"\x00")[:12]
    payload = json.loads(AESGCM(key).decrypt(iv, encrypted, None))

    assert payload == {
        "MID_V": "",
        "TimeStamp": "2026/12/11 12:00:00",
        "MID": "member-1",
        "GID": "group-1",
        "VCode": "",
    }
    assert list(payload) == ["MID_V", "TimeStamp", "MID", "GID", "VCode"]


def test_access_token_exchanges_and_caches(monkeypatch):
    set_credentials(monkeypatch)
    http = FakeHTTP()

    assert auth.get_access_token(http) == "access-1"
    assert auth.get_access_token(http) == "access-1"  # cached, no re-exchange

    assert http.exchange_count == 1
    exchange_url = http.posts_to("auth/exchange") and [
        u for u, _ in http.posts if "auth/exchange" in u
    ][0]
    assert exchange_url.startswith(
        "https://lovefood.openpoint.com.tw/LoveFood/api/v1/auth/exchange"
    )
    assert http.posts_to("auth/exchange")[0]["json"]["UniopenMemberToken"]
    http.assert_no_cf_worker()


def test_env_member_token_used_directly(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN", "captured-mid-v")
    http = FakeHTTP()

    assert stock.has_live_credentials() is True
    assert auth.get_access_token(http) == "access-1"
    assert http.posts_to("auth/exchange")[0]["json"] == {
        "UniopenMemberToken": "captured-mid-v"
    }


def test_env_member_token_extracted_from_url(monkeypatch):
    monkeypatch.setenv(
        "DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN",
        "https://lovefood.openpoint.com.tw/StoreMerchandiseMap"
        "?mid_v=abc%2Bdef%2Fghi&appver=5.76.0&gidsource=711app",
    )
    assert auth.get_env_member_token() == "abc+def/ghi"


def test_env_refresh_token_used_without_exchange(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_REFRESH_TOKEN", "captured-refresh")
    http = FakeHTTP()

    assert stock.has_live_credentials() is True
    assert auth.get_access_token(http) == "access-r1"
    assert auth.get_access_token(http) == "access-r1"  # cached
    assert http.exchange_count == 0
    assert http.refresh_count == 1
    assert http.posts_to("auth/refresh")[0]["json"] == {
        "RefreshToken": "captured-refresh"
    }


def test_env_refresh_token_expired_raises(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_REFRESH_TOKEN", "stale-refresh")
    http = FakeHTTP(refresh_statuses=[401])

    with pytest.raises(auth.SevenElevenAuthError, match="refresh expired"):
        auth.get_access_token(http)
    assert http.exchange_count == 0


def test_refresh_failure_falls_back_to_exchange(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_REFRESH_TOKEN", "stale-refresh")
    monkeypatch.setenv("DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN", "captured-mid-v")
    http = FakeHTTP(refresh_statuses=[401])

    assert auth.get_access_token(http) == "access-1"
    assert http.refresh_count == 1
    assert http.exchange_count == 1


def test_env_access_token_used_directly(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_ACCESS_TOKEN", "captured-access")
    http = FakeHTTP(detail_payload=DETAIL_PAYLOAD)

    assert stock.has_live_credentials() is True
    store = stock.store_stock("254878", 25.033, 121.565, session=http)

    assert store["stock_source"] == "live"
    assert http.exchange_count == 0
    assert http.refresh_count == 0
    assert http.posts_to("GetStoreDetail")[0]["headers"]["Authorization"] == (
        "Bearer captured-access"
    )


def test_env_access_token_expired_jwt_rejected(monkeypatch):
    def fake_jwt(exp):
        def enc(obj):
            raw = json.dumps(obj).encode()
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

        return f"{enc({'alg': 'none'})}.{enc({'exp': exp})}.sig"

    monkeypatch.setenv("DUSKDEAL_711_ACCESS_TOKEN", fake_jwt(exp=1))
    with pytest.raises(auth.SevenElevenAuthError, match="expired"):
        auth.get_access_token(FakeHTTP())


def test_no_local_credentials_raises_auth_missing_without_broker_request(monkeypatch):
    """The token broker is retired: a stale DUSKDEAL_711_TOKEN_URL alone
    must not produce a worker token request; get_access_token raises
    AuthMissingError instead."""
    monkeypatch.setenv("DUSKDEAL_711_TOKEN_URL", "https://broker.example.com")
    http = FakeHTTP(nearby_payload=NEARBY_PAYLOAD)

    assert stock.has_login_credentials() is False
    with pytest.raises(AuthMissingError):
        auth.get_access_token(http)
    with pytest.raises(AuthMissingError):
        stock.nearby_stock(25.033, 121.565, session=http)

    assert http.broker_count == 0
    assert http.posts == []
    http.assert_no_cf_worker()


def test_local_credentials_used_even_when_token_url_set(monkeypatch):
    set_credentials(monkeypatch)
    monkeypatch.setenv("DUSKDEAL_711_TOKEN_URL", "https://broker.example.com")
    http = FakeHTTP(detail_payload=DETAIL_PAYLOAD)

    store = stock.store_stock("254878", 25.033, 121.565, session=http)

    assert store["stock_source"] == "live"
    assert http.exchange_count == 1
    assert http.broker_count == 0


def test_nearby_live_normalizes_without_cf_worker(monkeypatch):
    set_credentials(monkeypatch)
    # Pin the time-based i珍食 rate so the test is clock-independent.
    monkeypatch.setattr(
        "adapters.seven_eleven_tw.catalog.current_discount_rate",
        lambda now=None: 0.65,
    )
    http = FakeHTTP(nearby_payload=NEARBY_PAYLOAD)

    stores = stock.nearby_stock(25.033, 121.565, session=http)

    http.assert_no_cf_worker()
    live_posts = http.posts_to("GetNearbyStoreList")
    assert live_posts[0]["json"] == {
        "CurrentLocation": {"Latitude": 25.033, "Longitude": 121.565},
        "SearchLocation": {"Latitude": 25.033, "Longitude": 121.565},
    }
    assert live_posts[0]["params"] == {"token": "access-1"}
    assert live_posts[0]["headers"]["Authorization"] == "Bearer access-1"

    assert len(stores) == 1
    store = stores[0]
    assert store["store_id"] == "254878"
    # The live stock payload carries no address/coords; no static
    # enrichment exists anymore, so they stay None.
    assert store["address"] is None
    assert store["latitude"] is None
    assert store["discount_rate"] == 0.65
    # Stock payloads carry no timestamp: updated_at is retrieval time (Taipei).
    assert isinstance(store["updated_at"], str)
    assert store["updated_at"].endswith("+08:00")
    assert store["stock_source"] == "live"
    assert store["total_qty"] == 3  # store RemainingQty, not the category sum
    assert store["distance_m"] == 42
    category = store["categories"][0]
    assert category["code"] == "101"
    assert category["name"] == "飯糰"
    products = category["subcategories"][0]["products"]
    # qty 0 filtered; price enrichment fails soft against the fake session.
    assert products == [{
        "code": None, "name": "鮭魚飯糰", "qty": 2,
        "price": None, "discounted_price": None, "picture_url": None,
    }]


def test_nearby_category_without_itemlist_is_preserved(monkeypatch):
    """GetNearbyStoreList summaries have no ItemList; categories must survive."""
    set_credentials(monkeypatch)
    payload = {
        "isSuccess": True,
        "element": {
            "StoreStockItemList": [
                {
                    "StoreNo": "254878",
                    "StoreName": "一零一",
                    "Distance": 10,
                    "RemainingQty": 7,
                    "CategoryStockItems": [
                        {"NodeID": 166, "Name": "三角飯糰", "RemainingQty": 7}
                    ],
                }
            ]
        },
    }
    http = FakeHTTP(nearby_payload=payload)

    stores = stock.nearby_stock(25.033, 121.565, session=http)

    category = stores[0]["categories"][0]
    assert category["code"] == "166"
    assert category["name"] == "三角飯糰"
    assert category["qty"] == 7
    assert category["subcategories"][0]["products"] == []


def test_nearby_live_fills_product_names_from_store_detail(monkeypatch):
    """Nearby summaries (no ItemList) are backfilled from GetStoreDetail."""
    set_credentials(monkeypatch)
    monkeypatch.setattr(
        "adapters.seven_eleven_tw.catalog.current_discount_rate",
        lambda now=None: 0.65,
    )
    nearby_payload = {
        "isSuccess": True,
        "element": {
            "StoreStockItemList": [
                {
                    "StoreNo": "254878",
                    "StoreName": "一零一",
                    "Distance": 10,
                    "RemainingQty": 2,
                    "CategoryStockItems": [
                        {"NodeID": 166, "Name": "三角飯糰", "RemainingQty": 2}
                    ],
                }
            ]
        },
    }
    detail_payload = {
        "isSuccess": True,
        "element": {
            "StoreStockItem": {
                "StoreNo": "254878",
                "StoreName": "一零一",
                "Distance": 10,
                "RemainingQty": 2,
                "CategoryStockItems": [
                    {
                        "NodeID": 166,
                        "Name": "三角飯糰",
                        "RemainingQty": 2,
                        "ItemList": [
                            {"ItemNo": "508083", "ItemName": "鮭魚飯糰", "RemainingQty": 2, "Price": 79.0, "ItemImageUrl": "https://example.test/508083.jpg"}
                        ],
                    }
                ],
            }
        },
    }
    http = FakeHTTP(nearby_payload=nearby_payload, detail_payload=detail_payload)

    stores = stock.nearby_stock(25.033, 121.565, session=http)

    assert stores[0]["total_qty"] == 2
    products = stores[0]["categories"][0]["subcategories"][0]["products"]
    assert products == [{
        "code": "508083", "name": "鮭魚飯糰", "qty": 2,
        "price": 79, "discounted_price": 51,
        "picture_url": "https://example.test/508083.jpg",
    }]
    detail_posts = http.posts_to("GetStoreDetail")
    assert len(detail_posts) == 1
    assert detail_posts[0]["json"]["StoreNo"] == "254878"


def test_nearby_live_keeps_summary_when_store_detail_fails(monkeypatch):
    """Detail backfill is fail-soft: a 500 keeps the category summary."""
    set_credentials(monkeypatch)
    nearby_payload = {
        "isSuccess": True,
        "element": {
            "StoreStockItemList": [
                {
                    "StoreNo": "254878",
                    "StoreName": "一零一",
                    "Distance": 10,
                    "RemainingQty": 2,
                    "CategoryStockItems": [
                        {"NodeID": 166, "Name": "三角飯糰", "RemainingQty": 2}
                    ],
                }
            ]
        },
    }
    http = FakeHTTP(nearby_payload=nearby_payload, detail_statuses=[500])

    stores = stock.nearby_stock(25.033, 121.565, session=http)

    category = stores[0]["categories"][0]
    assert category["qty"] == 2
    assert category["subcategories"][0]["products"] == []
    assert stores[0]["total_qty"] == 2


def test_enrich_stores_fills_product_names(monkeypatch):
    """enrich_stores() backfills product names on summary stores."""
    set_credentials(monkeypatch)
    monkeypatch.setattr(
        "adapters.seven_eleven_tw.catalog.current_discount_rate",
        lambda now=None: 0.65,
    )
    detail_payload = {
        "isSuccess": True,
        "element": {
            "StoreStockItem": {
                "StoreNo": "254878",
                "StoreName": "一零一",
                "Distance": 10,
                "RemainingQty": 2,
                "CategoryStockItems": [
                    {
                        "NodeID": 166,
                        "Name": "三角飯糰",
                        "RemainingQty": 2,
                        "ItemList": [
                            {"ItemNo": "508083", "ItemName": "鮭魚飯糰", "RemainingQty": 2, "Price": 79.0, "ItemImageUrl": "https://example.test/508083.jpg"}
                        ],
                    }
                ],
            }
        },
    }
    http = FakeHTTP(detail_payload=detail_payload)
    store = {
        "chain": "seven-eleven-tw",
        "store_id": "254878",
        "name": "一零一",
        "address": "台北市信義路1號",
        "latitude": 25.033,
        "longitude": 121.565,
        "distance_m": 10,
        "total_qty": 2,
        "categories": [
            {
                "code": "166",
                "name": "三角飯糰",
                "qty": 2,
                "subcategories": [
                    {"code": "166", "name": "三角飯糰", "qty": 2, "products": []}
                ],
            }
        ],
    }

    stock.enrich_stores([store], 25.033, 121.565, session=http)

    products = store["categories"][0]["subcategories"][0]["products"]
    assert products == [{
        "code": "508083", "name": "鮭魚飯糰", "qty": 2,
        "price": 79, "discounted_price": 51,
        "picture_url": "https://example.test/508083.jpg",
    }]


def test_nearby_without_credentials_raises_and_makes_no_network_calls():
    """No static fallback: without credentials the adapter fails loudly."""
    http = FakeHTTP()

    with pytest.raises(stock.SevenElevenError, match="credentials not configured"):
        stock.nearby_stock(25.033, 121.565, session=http)

    assert http.posts == []
    assert http.gets == []
    http.assert_no_cf_worker()


def test_store_without_credentials_raises_and_makes_no_network_calls():
    http = FakeHTTP()

    with pytest.raises(stock.SevenElevenError, match="credentials not configured"):
        stock.store_stock("254878", 25.033, 121.565, session=http)

    assert http.posts == []
    assert http.gets == []


def test_store_live_rejects_mismatched_store_no(monkeypatch):
    set_credentials(monkeypatch)
    payload = {
        "isSuccess": True,
        "element": {"StoreStockItem": {"StoreNo": "111111", "RemainingQty": 1}},
    }
    http = FakeHTTP(detail_payload=payload)

    with pytest.raises(stock.SevenElevenError, match="expected 254878"):
        stock.store_stock("254878", 25.033, 121.565, session=http)


def test_live_401_refreshes_token_once(monkeypatch):
    set_credentials(monkeypatch)
    http = FakeHTTP(detail_payload=DETAIL_PAYLOAD, detail_statuses=[401])

    store = stock.store_stock("254878", 25.033, 121.565, session=http)

    assert store["stock_source"] == "live"
    assert http.exchange_count == 1
    assert http.refresh_count == 1
    assert len(http.posts_to("GetStoreDetail")) == 2  # 401 + retry with refreshed token
    assert http.posts_to("GetStoreDetail")[1]["headers"]["Authorization"] == (
        "Bearer access-r1"
    )
    http.assert_no_cf_worker()


@pytest.mark.parametrize(
    "hour,minute,expected",
    [
        (9, 59, None),
        (10, 0, 0.65),
        (16, 59, 0.65),
        (17, 0, None),
        (18, 59, None),
        (19, 0, 0.8),
        (19, 59, 0.8),
        (20, 0, 0.65),
        (23, 59, 0.65),
        (0, 0, 0.65),
        (2, 59, 0.65),
        (3, 0, None),
    ],
)
def test_current_discount_rate_windows(hour, minute, expected):
    """i珍食: 65折 10:00-17:00 / 20:00-03:00, 8折 19:00-19:59, else None."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from adapters.seven_eleven_tw.catalog import current_discount_rate

    now = datetime(2026, 12, 12, hour, minute, tzinfo=ZoneInfo("Asia/Taipei"))
    assert current_discount_rate(now) == expected


def test_enrich_products_uses_time_based_discount(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from adapters.seven_eleven_tw import catalog as seven_catalog
    from adapters.base import normalize_name

    entry = {"name": "鮭魚飯糰", "price": 79, "picture_url": "https://example.test/x.png"}
    monkeypatch.setattr(
        seven_catalog, "_load_price_index",
        lambda session=None: {normalize_name("鮭魚飯糰"): entry},
    )

    # 19:00 window: 79 * 0.8 = 63.2 -> 63
    products = [{"code": "", "name": "鮭魚飯糰", "qty": 1,
                 "price": None, "discounted_price": None, "picture_url": None}]
    seven_catalog.enrich_products(
        products, now=datetime(2026, 12, 12, 19, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    )
    assert products[0]["price"] == 79
    assert products[0]["discounted_price"] == 63

    # No-window hour: price still looked up, discounted price stays None.
    products2 = [dict(products[0], discounted_price=None)]
    seven_catalog.enrich_products(
        products2, now=datetime(2026, 12, 12, 18, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    )
    assert products2[0]["price"] == 79
    assert products2[0]["discounted_price"] is None


def test_enrich_products_keeps_upstream_price_when_feed_misses(monkeypatch):
    """Feed miss must not wipe upstream Price/ItemImageUrl; discount still derives."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from adapters.seven_eleven_tw import catalog as seven_catalog

    monkeypatch.setattr(
        seven_catalog, "_load_price_index",
        lambda session=None: {},
    )

    products = [{"code": "508083", "name": "鮭魚飯糰", "qty": 1,
                 "price": 35, "discounted_price": None,
                 "picture_url": "https://example.test/up.jpg"}]
    seven_catalog.enrich_products(
        products, now=datetime(2026, 12, 12, 19, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    )

    assert products[0]["price"] == 35
    assert products[0]["picture_url"] == "https://example.test/up.jpg"
    assert products[0]["discounted_price"] == 28


def test_fill_store_info_enriches_address_and_coords(monkeypatch):
    """Stock payloads lack address/coords; _fill_store_info must fill
    them from the official store-search source (by store number)."""
    monkeypatch.setattr(
        stock, "stores_by_keyword",
        lambda store_id, **kw: [{
            "store_id": "262400", "name": "鹽埕",
            "address": "高雄市鹽埕區大仁路137號",
            "latitude": 22.62598, "longitude": 120.283281,
            "chain": "seven-eleven-tw",
        }],
    )
    # Warm-token call must fail soft against the dummy session here.
    monkeypatch.setattr(stock.auth, "get_access_token", lambda *a, **kw: "token")

    stores = [{
        "chain": "seven-eleven-tw", "store_id": "262400", "name": "鹽埕",
        "address": None, "latitude": None, "longitude": None,
        "distance_m": None, "categories": [],
    }]
    stock._fill_store_info(stores, 22.6247842, 120.2847437, http=object(), timeout=20)

    enriched = stores[0]
    assert enriched["address"] == "高雄市鹽埕區大仁路137號"
    assert enriched["latitude"] == 22.62598
    assert enriched["longitude"] == 120.283281
    assert "phone" not in enriched
    assert enriched["distance_m"] is not None and enriched["distance_m"] < 1000


def test_live_401_reexchanges_when_refresh_fails(monkeypatch):
    set_credentials(monkeypatch)
    http = FakeHTTP(
        detail_payload=DETAIL_PAYLOAD, detail_statuses=[401], refresh_statuses=[401]
    )

    store = stock.store_stock("254878", 25.033, 121.565, session=http)

    assert store["stock_source"] == "live"
    assert http.refresh_count == 1
    assert http.exchange_count == 2  # initial + forced re-exchange
    assert len(http.posts_to("GetStoreDetail")) == 2
    http.assert_no_cf_worker()


def test_search_stores_merges_live_stock_near_reference(monkeypatch):
    """Nationwide directory hits near the reference point carry the
    same stock fields as nearby; far hits carry null stock fields."""
    monkeypatch.setattr(
        stock, "stores_by_keyword",
        lambda keyword, **kw: [
            {"store_id": "262400", "name": "鹽埕",
             "address": "高雄市鹽埕區大仁路137號",
             "latitude": 22.62598, "longitude": 120.283281,
             "chain": "seven-eleven-tw"},
            {"store_id": "111111", "name": "台北店",
             "address": "台北市信義路1號",
             "latitude": 25.033, "longitude": 121.565,
             "chain": "seven-eleven-tw"},
        ],
    )
    monkeypatch.setattr(
        stock, "_nearby_stock_live",
        lambda lat, lng, http, timeout, fill_info=True: [{
            "chain": "seven-eleven-tw", "store_id": "262400", "name": "鹽埕",
            "address": None, "latitude": None, "longitude": None,
            "distance_m": 200.7, "updated_at": "2026-12-12T13:00:00+08:00",
            "discount_rate": 0.65, "total_qty": 1,
            "categories": [{"code": "101", "name": "飯糰", "qty": 1, "subcategories": []}],
            "stock_source": "live",
        }],
    )

    hits = stock.search_stores("鹽埕", 22.6247842, 120.2847437, session=object())
    by_id = {h["store_id"]: h for h in hits}
    near = by_id["262400"]
    assert near["total_qty"] == 1
    assert near["categories"] and near["stock_source"] == "live"
    assert near["address"] == "高雄市鹽埕區大仁路137號"  # directory address kept

    far = by_id["111111"]
    assert far["total_qty"] is None
    assert far["categories"] == []
    assert far["stock_source"] is None


def test_search_stores_backfills_product_names_on_merged_hits(monkeypatch):
    """Near search hits merged from enrich=False summaries get product
    names backfilled from GetStoreDetail, like nearby/store."""
    set_credentials(monkeypatch)
    monkeypatch.setattr(
        "adapters.seven_eleven_tw.catalog.current_discount_rate",
        lambda now=None: 0.65,
    )
    monkeypatch.setattr(
        stock, "stores_by_keyword",
        lambda keyword, **kw: [
            {"store_id": "254878", "name": "一零一",
             "address": "台北市信義路1號",
             "latitude": 25.033, "longitude": 121.565,
             "chain": "seven-eleven-tw"},
        ],
    )
    monkeypatch.setattr(
        stock, "_nearby_stock_live",
        lambda lat, lng, http, timeout, fill_info=True: [{
            "chain": "seven-eleven-tw", "store_id": "254878", "name": "一零一",
            "address": None, "latitude": None, "longitude": None,
            "distance_m": 0.0, "updated_at": "2026-12-12T13:00:00+08:00",
            "discount_rate": 0.65, "total_qty": 2,
            "categories": [{
                "code": "166", "name": "三角飯糰", "qty": 2,
                "subcategories": [
                    {"code": "166", "name": "三角飯糰", "qty": 2, "products": []}
                ],
            }],
            "stock_source": "live",
        }],
    )
    http = FakeHTTP(detail_payload={
        "isSuccess": True,
        "element": {
            "StoreStockItem": {
                "StoreNo": "254878",
                "StoreName": "一零一",
                "Distance": 0,
                "RemainingQty": 2,
                "CategoryStockItems": [
                    {
                        "NodeID": 166,
                        "Name": "三角飯糰",
                        "RemainingQty": 2,
                        "ItemList": [
                            {"ItemNo": "508083", "ItemName": "鮭魚飯糰",
                             "RemainingQty": 2, "Price": 79.0,
                             "ItemImageUrl": "https://example.test/508083.jpg"}
                        ],
                    }
                ],
            }
        },
    })

    hits = stock.search_stores("一零一", 25.033, 121.565, session=http)

    hit = hits[0]
    assert hit["total_qty"] == 2
    products = hit["categories"][0]["subcategories"][0]["products"]
    assert products == [{
        "code": "508083", "name": "鮭魚飯糰", "qty": 2,
        "price": 79, "discounted_price": 51,
        "picture_url": "https://example.test/508083.jpg",
    }]
    assert len(http.posts_to("GetStoreDetail")) == 1


def test_search_stores_fetches_detail_for_near_hit_missing_from_nearby(monkeypatch):
    """Near hits absent from the (truncated) nearby list are resolved
    with their own GetStoreDetail instead of staying null."""
    set_credentials(monkeypatch)
    monkeypatch.setattr(
        "adapters.seven_eleven_tw.catalog.current_discount_rate",
        lambda now=None: 0.65,
    )
    monkeypatch.setattr(
        stock, "stores_by_keyword",
        lambda keyword, **kw: [
            {"store_id": "254878", "name": "一零一",
             "address": "台北市信義路1號",
             "latitude": 25.033, "longitude": 121.565,
             "chain": "seven-eleven-tw"},
        ],
    )
    monkeypatch.setattr(
        stock, "_nearby_stock_live",
        lambda lat, lng, http, timeout, fill_info=True: [],
    )
    http = FakeHTTP(detail_payload={
        "isSuccess": True,
        "element": {
            "StoreStockItem": {
                "StoreNo": "254878",
                "StoreName": "一零一",
                "Distance": 0,
                "RemainingQty": 2,
                "CategoryStockItems": [
                    {
                        "NodeID": 166,
                        "Name": "三角飯糰",
                        "RemainingQty": 2,
                        "ItemList": [
                            {"ItemNo": "508083", "ItemName": "鮭魚飯糰",
                             "RemainingQty": 2, "Price": 79.0,
                             "ItemImageUrl": "https://example.test/508083.jpg"}
                        ],
                    }
                ],
            }
        },
    })

    hits = stock.search_stores("一零一", 25.033, 121.565, session=http)

    hit = hits[0]
    assert hit["total_qty"] == 2
    assert hit["stock_source"] == "live"
    products = hit["categories"][0]["subcategories"][0]["products"]
    assert products == [{
        "code": "508083", "name": "鮭魚飯糰", "qty": 2,
        "price": 79, "discounted_price": 51,
        "picture_url": "https://example.test/508083.jpg",
    }]
    assert len(http.posts_to("GetStoreDetail")) == 1


def test_search_stores_near_hit_detail_zero_stock_is_live_zero(monkeypatch):
    """A near hit absent from nearby whose detail shows zero stock is
    queried-zero (total_qty 0 / live), not null."""
    set_credentials(monkeypatch)
    monkeypatch.setattr(
        "adapters.seven_eleven_tw.catalog.current_discount_rate",
        lambda now=None: 0.65,
    )
    monkeypatch.setattr(
        stock, "stores_by_keyword",
        lambda keyword, **kw: [
            {"store_id": "254878", "name": "一零一",
             "address": "台北市信義路1號",
             "latitude": 25.033, "longitude": 121.565,
             "chain": "seven-eleven-tw"},
        ],
    )
    monkeypatch.setattr(
        stock, "_nearby_stock_live",
        lambda lat, lng, http, timeout, fill_info=True: [],
    )
    http = FakeHTTP(detail_payload={
        "isSuccess": True,
        "element": {
            "StoreStockItem": {
                "StoreNo": "254878",
                "StoreName": "一零一",
                "Distance": 0,
                "RemainingQty": 0,
                "CategoryStockItems": [
                    {
                        "NodeID": 166,
                        "Name": "三角飯糰",
                        "RemainingQty": 0,
                        "ItemList": [
                            {"ItemNo": "508083", "ItemName": "鮭魚飯糰",
                             "RemainingQty": 0, "Price": 79.0,
                             "ItemImageUrl": "https://example.test/508083.jpg"}
                        ],
                    }
                ],
            }
        },
    })

    hits = stock.search_stores("一零一", 25.033, 121.565, session=http)

    hit = hits[0]
    assert hit["total_qty"] == 0
    assert hit["categories"] == []
    assert hit["stock_source"] == "live"


def test_store_stock_nonexistent_store_returns_none(monkeypatch):
    """GetStoreDetail fails generically for unknown store numbers;
    _store_stock_live must map that to None (store_not_found), not
    mask it as an upstream error."""
    monkeypatch.setattr(
        stock, "_post_live",
        lambda *a, **kw: (_ for _ in ()).throw(stock.SevenElevenError("請稍後再試試看!")),
    )
    monkeypatch.setattr(stock, "_store_exists", lambda *a, **kw: False)
    assert stock._store_stock_live("999999", 25.033, 121.565, http=object(), timeout=20) is None

    # When existence is unknown, the original upstream error surfaces.
    monkeypatch.setattr(stock, "_store_exists", lambda *a, **kw: None)
    with pytest.raises(stock.SevenElevenError):
        stock._store_stock_live("999999", 25.033, 121.565, http=object(), timeout=20)


def _enable_proxy(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_PROXY_URL", "https://proxy.example.com")


def _fake_proxy(monkeypatch, calls, payload=None, error=None):
    def fake(url, body, params=None, timeout=20, session=None):
        calls.append(
            {"url": url, "body": body, "params": params,
             "timeout": timeout, "session": session}
        )
        if error is not None:
            raise error
        return NEARBY_PAYLOAD if payload is None else payload

    monkeypatch.setattr(stock, "proxy_post_json", fake)


def test_mode_login_handler_posts_directly_to_lovefood(monkeypatch):
    set_credentials(monkeypatch)
    http = FakeHTTP(nearby_payload=NEARBY_PAYLOAD)

    handler = stock.MODE_HANDLERS["login"]["nearby"]
    stores = handler(25.033, 121.565, session=http, enrich=False)

    assert stores[0]["store_id"] == "254878"
    assert stores[0]["stock_source"] == "live"
    live_posts = http.posts_to("GetNearbyStoreList")
    assert live_posts and live_posts[0]["headers"]["Authorization"] == "Bearer access-1"
    assert live_posts[0]["params"] == {"token": "access-1"}
    assert all("proxy.example.com" not in url for url in http.urls)


def test_mode_proxy_handler_posts_to_worker_without_token(monkeypatch):
    _enable_proxy(monkeypatch)
    calls: list[dict] = []
    _fake_proxy(monkeypatch, calls)
    http = FakeHTTP()  # witness session: must stay untouched

    assert stock.has_login_credentials() is False
    assert stock.proxy_available() is True
    handler = stock.MODE_HANDLERS["proxy"]["nearby"]
    stores = handler(25.033, 121.565, session=http, enrich=False)

    assert stores[0]["store_id"] == "254878"
    assert len(calls) == 1
    assert calls[0]["url"] == (
        "https://proxy.example.com/proxy/711/GetNearbyStoreList"
    )
    assert calls[0]["body"] == {
        "CurrentLocation": {"Latitude": 25.033, "Longitude": 121.565},
        "SearchLocation": {"Latitude": 25.033, "Longitude": 121.565},
    }
    assert calls[0]["params"] is None
    assert calls[0]["session"] is http
    assert "Authorization" not in str(calls)
    assert "token" not in str(calls[0]["params"])
    assert http.posts == []


def test_mode_predicates_distinguish_login_and_proxy(monkeypatch):
    assert stock.has_login_credentials() is False
    assert stock.proxy_available() is False
    # Single source of truth: stock delegates to auth.
    assert auth.proxy_available() is False
    assert auth.get_proxy_url() is None
    assert stock.has_live_credentials() is False

    _enable_proxy(monkeypatch)
    assert stock.proxy_available() is True
    assert auth.proxy_available() is True
    assert auth.get_proxy_url() == "https://proxy.example.com"
    assert stock.has_live_credentials() is True

    monkeypatch.setenv("DUSKDEAL_711_ACCESS_TOKEN", "captured-access")
    assert stock.has_login_credentials() is True


def test_bundled_proxy_default_env_override_and_empty_opt_out(monkeypatch):
    # Bundled default (patched to a sentinel here) applies with no env.
    monkeypatch.setattr(auth, "SEVEN_ELEVEN_PROXY_URL", "https://bundled.example")
    monkeypatch.delenv("DUSKDEAL_711_PROXY_URL", raising=False)
    assert auth.get_proxy_url() == "https://bundled.example"
    assert auth.proxy_available() is True
    # Env overrides bundled.
    monkeypatch.setenv("DUSKDEAL_711_PROXY_URL", "https://proxy.example.com/")
    assert auth.get_proxy_url() == "https://proxy.example.com"
    # Empty env is the explicit opt-out: proxy unavailable.
    monkeypatch.setenv("DUSKDEAL_711_PROXY_URL", "")
    assert auth.get_proxy_url() is None
    assert auth.proxy_available() is False
    assert stock.proxy_available() is False


def test_post_live_login_transport_error_redacts_access_token(monkeypatch):
    """Regression: requests exception text embeds ``?token=<access>``;
    it must never reach the user-visible SevenElevenError."""
    monkeypatch.setenv("DUSKDEAL_711_ACCESS_TOKEN", "SECRET123")

    class RaisingHTTP:
        def post(self, url, **kwargs):
            raise requests.ConnectionError(
                f"HTTPSConnectionPool(host='lovefood.openpoint.com.tw'): "
                f"Max retries exceeded with url: "
                f"/LoveFood/api/Search/FrontendStoreItemStock/"
                f"GetNearbyStoreList?token=SECRET123 (Caused by NewConnectionError)"
            )

    with pytest.raises(stock.SevenElevenError) as excinfo:
        stock._post_live(
            stock.NEARBY_STORE_LIST_PATH, {}, RaisingHTTP(), 20, mode="login"
        )

    assert "SECRET123" not in str(excinfo.value)
    assert "token=***" in str(excinfo.value)


def test_mode_resolver_falls_back_from_login_401_to_proxy(monkeypatch):
    set_credentials(monkeypatch)
    _enable_proxy(monkeypatch)
    http = FakeHTTP(nearby_payload=NEARBY_PAYLOAD, nearby_statuses=[401, 401])
    monkeypatch.setattr(stock, "http_client", lambda session=None: http)
    calls: list[dict] = []
    _fake_proxy(monkeypatch, calls)

    adapter = adapter_from_module(stock)
    stores, _warnings = adapter.nearby(25.033, 121.565, enrich=False)

    assert stores[0]["store_id"] == "254878"
    assert http.exchange_count == 1
    assert http.refresh_count == 1
    assert len(http.posts_to("GetNearbyStoreList")) == 2  # 401 + retry 401
    assert len(calls) == 1
    assert calls[0]["url"] == (
        "https://proxy.example.com/proxy/711/GetNearbyStoreList"
    )


def test_mode_login_401_persistent_raises_auth_expired(monkeypatch):
    set_credentials(monkeypatch)
    http = FakeHTTP(nearby_payload=NEARBY_PAYLOAD, nearby_statuses=[401, 401])

    with pytest.raises(AuthExpiredError):
        stock.nearby_stock(25.033, 121.565, session=http, enrich=False)


def test_mode_proxy_non_json_raises_plain_error_without_fallback(monkeypatch):
    _enable_proxy(monkeypatch)
    http = FakeHTTP()
    monkeypatch.setattr(stock, "http_client", lambda session=None: http)
    calls: list[dict] = []
    _fake_proxy(
        monkeypatch,
        calls,
        error=AdapterError("proxy request failed: non-JSON response: boom"),
    )

    adapter = adapter_from_module(stock)
    with pytest.raises(stock.SevenElevenError) as excinfo:
        adapter.nearby(25.033, 121.565, enrich=False)

    assert not isinstance(excinfo.value, (AuthMissingError, AuthExpiredError))
    assert len(calls) == 1


def test_mode_enrich_stores_proxy_only_uses_proxy_transport(monkeypatch):
    """Proxy-only deployment: enrich_stores (no explicit mode, as the
    generic Adapter hook calls it) must enrich via the worker proxy,
    not per-store doomed login attempts."""
    _enable_proxy(monkeypatch)
    assert stock.has_login_credentials() is False
    assert stock.proxy_available() is True
    calls: list[dict] = []
    _fake_proxy(monkeypatch, calls, payload=DETAIL_PAYLOAD)
    http = FakeHTTP()  # witness: login transport must stay untouched
    store = {
        "chain": "seven-eleven-tw",
        "store_id": "254878",
        "name": "一零一",
        "address": "台北市信義路1號",
        "latitude": 25.033,
        "longitude": 121.565,
        "distance_m": 0.0,
        "total_qty": 2,
        "categories": [{
            "code": "166", "name": "三角飯糰", "qty": 2,
            "subcategories": [
                {"code": "166", "name": "三角飯糰", "qty": 2, "products": []}
            ],
        }],
    }

    stock.enrich_stores([store], 25.033, 121.565, session=http)

    products = store["categories"][0]["subcategories"][0]["products"]
    assert [p["name"] for p in products] == ["鮭魚飯糰"]
    assert [c["url"] for c in calls] == [
        "https://proxy.example.com/proxy/711/GetStoreDetail"
    ]
    assert http.posts == []
    assert http.exchange_count == 0


def test_mode_enrich_stores_with_login_credentials_uses_login(monkeypatch):
    """Login-available deployment: enrich_stores keeps the direct
    login transport (proxy mock must stay uncalled)."""
    set_credentials(monkeypatch)
    _enable_proxy(monkeypatch)
    calls: list[dict] = []
    _fake_proxy(monkeypatch, calls, payload=DETAIL_PAYLOAD)
    http = FakeHTTP(detail_payload=DETAIL_PAYLOAD)
    store = {
        "chain": "seven-eleven-tw",
        "store_id": "254878",
        "name": "一零一",
        "address": "台北市信義路1號",
        "latitude": 25.033,
        "longitude": 121.565,
        "distance_m": 0.0,
        "total_qty": 2,
        "categories": [{
            "code": "166", "name": "三角飯糰", "qty": 2,
            "subcategories": [
                {"code": "166", "name": "三角飯糰", "qty": 2, "products": []}
            ],
        }],
    }

    stock.enrich_stores([store], 25.033, 121.565, session=http)

    products = store["categories"][0]["subcategories"][0]["products"]
    assert [p["name"] for p in products] == ["鮭魚飯糰"]
    assert calls == []
    detail_posts = http.posts_to("GetStoreDetail")
    assert len(detail_posts) == 1
    assert detail_posts[0]["headers"]["Authorization"] == "Bearer access-1"


def test_mode_exchange_auth_marker_rejection_is_expired(monkeypatch):
    """HTTP-200 payload rejection carrying a known auth-failure
    message classifies as expired (resolver may fall back)."""
    monkeypatch.setenv("DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN", "captured-mid-v")
    http = FakeHTTP(exchange_payload={
        "isSuccess": False, "message": "授權已過期，請重新登入",
    })

    with pytest.raises(AuthExpiredError, match="重新登入"):
        auth.get_access_token(http)
    assert http.exchange_count == 1


def test_mode_resolver_falls_back_on_auth_marker_exchange_rejection(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN", "captured-mid-v")
    _enable_proxy(monkeypatch)
    http = FakeHTTP(
        exchange_payload={"isSuccess": False, "message": "授權已過期，請重新登入"},
        nearby_payload=NEARBY_PAYLOAD,
    )
    monkeypatch.setattr(stock, "http_client", lambda session=None: http)
    calls: list[dict] = []
    _fake_proxy(monkeypatch, calls)

    adapter = adapter_from_module(stock)
    stores, _warnings = adapter.nearby(25.033, 121.565, enrich=False)

    assert stores[0]["store_id"] == "254878"
    assert len(calls) == 1


def test_mode_exchange_non_auth_rejection_is_plain_without_fallback(monkeypatch):
    """HTTP-200 payload rejection with a non-auth message (e.g. an
    upstream outage) is a plain error: no AuthExpired classification
    and no resolver fallback to proxy."""
    monkeypatch.setenv("DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN", "captured-mid-v")
    _enable_proxy(monkeypatch)
    http = FakeHTTP(
        exchange_payload={"isSuccess": False, "message": "系統忙碌，請稍後再試"},
        nearby_payload=NEARBY_PAYLOAD,
    )
    monkeypatch.setattr(stock, "http_client", lambda session=None: http)
    calls: list[dict] = []
    _fake_proxy(monkeypatch, calls)

    adapter = adapter_from_module(stock)
    with pytest.raises(stock.SevenElevenError) as excinfo:
        adapter.nearby(25.033, 121.565, enrich=False)

    assert not isinstance(excinfo.value, (AuthMissingError, AuthExpiredError))
    assert calls == []


def test_distance_m_rounded_to_one_decimal():
    store = stock._normalize_live_store(
        {"StoreNo": "262400", "StoreName": "鹽埕", "Distance": 200.71865300834247,
         "RemainingQty": 1},
        22.6247842, 120.2847437, 0.65,
    )
    assert store["distance_m"] == 200.7
