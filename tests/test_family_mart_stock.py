"""Tests for the FamilyMart adapter, using a fake HTTP session."""

import pytest

from adapters.family_mart_tw.stock import FamilyMartError, nearby_stock, store_stock

PAYLOAD = {
    "code": 1,
    "data": [
        {
            "oldPKey": "007122",
            "name": "全家高雄大仁店",
            "tel": "07-5316187",
            "longitude": 120.28531,
            "latitude": 22.625015,
            "distance": 70.2,
            "address": "高雄市鹽埕區大仁路５９號",
            "updateDate": "2026-12-11T12:40:02+08:00",
            "info": [
                {
                    "code": "A",
                    "name": "飯糰手卷",
                    "qty": 8,
                    "categories": [
                        {
                            "code": "063",
                            "name": "飯糰二配",
                            "qty": 8,
                            "products": [
                                {"code": "0632002", "name": "二配鮪魚飯糰", "qty": 3},
                                {"code": "0000000", "name": "已售完飯糰", "qty": 0},
                            ],
                        }
                    ],
                }
            ],
        }
    ],
}


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeGetResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeSession:
    """MapProductInfo POSTs plus retail-search GETs for price enrichment."""

    def __init__(self, payload):
        self.payload = payload
        self.calls = []
        self.get_calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse(self.payload)

    def get(self, url, params=None, headers=None, timeout=None):
        self.get_calls.append((url, params))
        # Direct price lookup for the tuna rice ball in PAYLOAD.
        return FakeGetResponse({
            "isSuccess": True,
            "result": {"storeInfo": {"product": [{
                "id": "product-0632002", "name": "二配鮪魚飯糰",
                "price": "35", "image": "https://example.test/0632002.png",
            }]}},
        })


def test_nearby_stock_normalizes_and_filters_zero_qty():
    session = FakeSession(PAYLOAD)
    stores = nearby_stock(22.62477, 120.28468, session=session)

    assert session.calls[0][1]["json"]["ProjectCode"] == "202106302"
    assert len(stores) == 1
    store = stores[0]
    assert store["chain"] == "family-mart-tw"
    assert store["store_id"] == "007122"
    assert store["distance_m"] == 70.2
    assert store["discount_rate"] == 0.7
    assert store["stock_source"] == "live"
    assert "phone" not in store
    assert store["total_qty"] == 3
    products = store["categories"][0]["subcategories"][0]["products"]
    # Price comes from the direct retail-search lookup: 35 -> 7折 = 25
    # (Math.round half-up, matching Friendly-Cat's display math).
    assert products == [{
        "code": "0632002", "name": "二配鮪魚飯糰", "qty": 3,
        "price": 35, "discounted_price": 25,
        "picture_url": "https://example.test/0632002.png",
    }]
    assert session.get_calls[0][1]["keyword"] == "product-0632002"


def test_store_stock_matches_by_id():
    session = FakeSession(PAYLOAD)
    assert store_stock("007122", 22.62477, 120.28468, session=session)["name"] == "全家高雄大仁店"
    assert store_stock("999999", 22.62477, 120.28468, session=session) is None


def test_store_stock_accepts_catalog_pkeynew(monkeypatch):
    """Search hits far from the reference carry the directory pkeynew
    (e.g. 022915); store_stock must resolve it back to the stock
    oldPKey entry instead of report-not-found."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "get_store",
        lambda store_id, session=None: {
            "store_id": "022915", "name": "全家高雄大仁店",
            "address": "高雄市鹽埕區大仁路59號",
            "latitude": 22.625015, "longitude": 120.285308,
            "chain": "family-mart-tw",
        } if store_id == "022915" else None,
    )
    session = FakeSession(PAYLOAD)
    store = store_stock("022915", 22.62477, 120.28468, session=session)
    assert store is not None
    # Canonical emitted id is the directory pkeynew, not the stock
    # oldPKey (007122) — same store must carry one id on every path.
    assert store["store_id"] == "022915"
    assert store["name"] == "全家高雄大仁店"
    # distance_m must be relative to the caller's reference point,
    # not the ~0m from the catalog-coordinate lookup used to resolve.
    assert store["distance_m"] == family_stock._distance_m(
        22.62477, 120.28468, store["latitude"], store["longitude"]
    )


def test_search_stores_merges_live_stock(monkeypatch):
    """Nationwide directory hits near the reference point carry the
    same stock fields as nearby; far hits carry null stock fields."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [
            {"store_id": "022915", "name": "全家高雄大仁店",
             "address": "高雄市鹽埕區大仁路59號",
             "latitude": 22.625015, "longitude": 120.285308,
             "chain": "family-mart-tw"},
            {"store_id": "999999", "name": "全家台北店",
             "address": "台北市信義路1號",
             "latitude": 25.033, "longitude": 121.565,
             "chain": "family-mart-tw"},
        ],
    )

    hits = family_stock.search_stores(
        "大仁", 22.62477, 120.28468, session=FakeSession(PAYLOAD)
    )
    by_name = {h["name"]: h for h in hits}
    near = by_name["全家高雄大仁店"]
    # Merged hits keep the canonical directory pkeynew (022915); the
    # stock oldPKey (007122) is an internal alias, still accepted as
    # store input, so search -> store chaining works either way.
    assert near["store_id"] == "022915"
    assert near["total_qty"] == 3
    assert near["categories"] and near["stock_source"] == "live"
    assert near["discount_rate"] == 0.7

    far = by_name["全家台北店"]
    assert far["total_qty"] is None
    assert far["categories"] == []
    assert far["stock_source"] is None


def test_unexpected_payload_raises():
    with pytest.raises(FamilyMartError):
        nearby_stock(22.62477, 120.28468, session=FakeSession({"code": 0, "data": None}))


def test_family_mart_declares_direct_only_mode():
    from adapters import registry
    from adapters.base import Mode
    from adapters.family_mart_tw import stock as family_stock

    adapter = registry.get("family-mart-tw")
    assert adapter.modes == (Mode.DIRECT,)
    assert adapter.mode_available(Mode.LOGIN) is False
    assert family_stock.MODE_HANDLERS == {
        "direct": {
            "nearby": family_stock.nearby_stock,
            "store": family_stock.store_stock,
            "search": None,
        }
    }
