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

from adapters.seven_eleven_tw import auth, stock

_ENV_VARS = [
    "DUSKDEAL_711_MALL_KEY",
    "DUSKDEAL_711_MID",
    "DUSKDEAL_711_GID",
    "DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN",
    "DUSKDEAL_711_REFRESH_TOKEN",
    "DUSKDEAL_711_ACCESS_TOKEN",
    "DUSKDEAL_711_TOKEN_URL",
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
    # Explicitly disable the bundled token broker for unit tests.
    monkeypatch.setenv("DUSKDEAL_711_TOKEN_URL", "")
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
        refresh_statuses=None,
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
        self._refresh_statuses = list(refresh_statuses or [])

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
    with pytest.raises(auth.SevenElevenAuthError):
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


def test_broker_token_used_without_local_credentials(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_TOKEN_URL", "https://broker.example.com")
    http = FakeHTTP(nearby_payload=NEARBY_PAYLOAD)

    assert stock.has_live_credentials() is True
    stores = stock.nearby_stock(25.033, 121.565, session=http)

    assert http.broker_count == 1
    assert http.exchange_count == 0
    assert stores[0]["stock_source"] == "live"
    assert http.posts_to("GetNearbyStoreList")[0]["headers"]["Authorization"] == (
        "Bearer broker-access-1"
    )
    http.assert_no_cf_worker()


def test_broker_failure_is_wrapped(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_TOKEN_URL", "https://broker.example.com")
    http = FakeHTTP()
    http.broker_status = 502

    with pytest.raises(auth.SevenElevenAuthError, match="token broker"):
        auth.get_access_token(http)


def test_local_credentials_take_precedence_over_broker(monkeypatch):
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


def test_distance_m_rounded_to_one_decimal():
    store = stock._normalize_live_store(
        {"StoreNo": "262400", "StoreName": "鹽埕", "Distance": 200.71865300834247,
         "RemainingQty": 1},
        22.6247842, 120.2847437, 0.65,
    )
    assert store["distance_m"] == 200.7
