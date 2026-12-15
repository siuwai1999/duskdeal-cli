"""P1/P3 tests: enrichment must not run for stores that get discarded.

- FamilyMart ``store_stock`` scans nearby unenriched, enriches only the
  matched store (including the pkeynew second-lookup path).
- ``nearby --chain all --limit N`` enriches only the merged winners.
- ``search --limit`` reaches the adapter, which slices by distance
  before merging live stock.
- Optional enrichment requests use a short (<=5s) timeout.
"""

from __future__ import annotations

import json
import types

import pytest

from adapters import registry
from adapters.family_mart_tw.stock import nearby_stock, store_stock


def _store(old_pkey, name, code, product_name):
    return {
        "oldPKey": old_pkey, "name": name, "address": "高雄市",
        "longitude": 120.28531, "latitude": 22.625015, "distance": 100.0,
        "updateDate": "2026-12-11T12:40:02+08:00",
        "info": [{
            "code": "A", "qty": 1,
            "categories": [{
                "code": "063", "name": "飯糰二配", "qty": 1,
                "products": [{"code": code, "name": product_name, "qty": 1}],
            }],
        }],
    }


TWO_STORES = {
    "code": 1,
    "data": [
        _store("007122", "全家第一店", "111", "鮪魚飯糰"),
        _store("007123", "全家第二店", "222", "鮭魚飯糰"),
    ],
}


class FakeSession:
    """MapProductInfo POST + retail-search GETs, recording keywords."""

    def __init__(self, payload=None, fail_gets=False):
        self.payload = payload if payload is not None else TWO_STORES
        self.fail_gets = fail_gets
        self.get_calls = []  # (params, timeout)

    def post(self, url, **kwargs):
        payload = self.payload

        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return payload

        return Resp()

    def get(self, url, params=None, headers=None, timeout=None):
        self.get_calls.append((params, timeout))
        if self.fail_gets:
            raise ConnectionError("down")
        keyword = (params or {}).get("keyword", "")
        items = []
        for code, name in (("111", "鮪魚飯糰"), ("222", "鮭魚飯糰")):
            if f"product-{code}" in keyword:
                items.append({
                    "id": f"product-{code}", "name": f"二配{name}",
                    "price": "35", "image": f"https://example.test/{code}.png",
                })

        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {
                    "isSuccess": True,
                    "result": {"storeInfo": {"product": items}},
                }

        return Resp()

    @property
    def requested_codes(self) -> str:
        return ",".join(p.get("keyword", "") for p, _ in self.get_calls)

    @property
    def timeouts(self):
        return [t for _, t in self.get_calls]


def test_family_nearby_enrich_false_skips_price_lookups():
    session = FakeSession()
    stores = nearby_stock(22.62477, 120.28468, session=session, enrich=False)
    assert session.get_calls == []
    product = stores[0]["categories"][0]["subcategories"][0]["products"][0]
    assert product["price"] is None


def test_family_store_enriches_only_matched_store():
    session = FakeSession()
    store = store_stock("007122", 22.62477, 120.28468, session=session)
    assert store["name"] == "全家第一店"
    # Only the matched store's product code was price-looked-up; the
    # other nearby store (scanned and discarded) cost no GETs.
    assert "product-111" in session.requested_codes
    assert "product-222" not in session.requested_codes
    product = store["categories"][0]["subcategories"][0]["products"][0]
    assert product["price"] == 35


def test_family_store_pkeynew_path_enriches_only_matched(monkeypatch):
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "get_store",
        lambda store_id, session=None: {
            "store_id": "022915", "name": "全家第二店",
            "address": "高雄市", "latitude": 22.625015, "longitude": 120.285308,
            "chain": "family-mart-tw",
        } if store_id == "022915" else None,
    )
    session = FakeSession()
    store = store_stock("022915", 22.62477, 120.28468, session=session)
    assert store["name"] == "全家第二店"
    assert "product-222" in session.requested_codes
    assert "product-111" not in session.requested_codes


def test_family_search_limit_slices_before_merge_and_enrich(monkeypatch):
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [
            {"store_id": "D2", "name": "全家第二店", "address": "高雄市",
             "latitude": 22.626, "longitude": 120.286, "chain": "family-mart-tw"},
            {"store_id": "D1", "name": "全家第一店", "address": "高雄市",
             "latitude": 22.6251, "longitude": 120.2854, "chain": "family-mart-tw"},
        ],
    )
    session = FakeSession()
    hits = family_stock.search_stores(
        "全家", 22.62477, 120.28468, session=session, limit=1,
    )
    assert [h["name"] for h in hits] == ["全家第一店"]  # nearest directory hit
    assert hits[0]["store_id"] == "D1"  # canonical directory id kept when merging
    assert "product-111" in session.requested_codes
    assert "product-222" not in session.requested_codes


def test_family_search_zero_stock_near_hit_reports_zero_not_null(monkeypatch):
    """Upstream omits zero-stock stores: a near directory hit missing
    from a *successful* nearby merge is queried-and-zero, not null."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [
            {"store_id": "D1", "name": "全家第一店", "address": "高雄市",
             "latitude": 22.6251, "longitude": 120.2854, "chain": "family-mart-tw"},
            {"store_id": "D3", "name": "全家第三店", "address": "高雄市",
             "latitude": 22.6252, "longitude": 120.2855, "chain": "family-mart-tw"},
            {"store_id": "D9", "name": "全家台北店", "address": "台北市",
             "latitude": 25.033, "longitude": 121.565, "chain": "family-mart-tw"},
        ],
    )
    # Nearby payload contains only 第一店; 第三店 is near but omitted
    # upstream (zero stock), 台北店 is far (never queried for stock).
    payload = {"code": 1, "data": [TWO_STORES["data"][0]]}
    hits = family_stock.search_stores(
        "全家", 22.62477, 120.28468, session=FakeSession(payload)
    )
    by_name = {h["name"]: h for h in hits}

    assert by_name["全家第一店"]["total_qty"] == 1  # merged normally

    zero = by_name["全家第三店"]
    assert zero["total_qty"] == 0
    assert zero["stock_source"] == "live"
    assert zero["categories"] == []
    assert zero["store_id"] == "D3"  # directory id kept (no stock oldPKey)

    far = by_name["全家台北店"]
    assert far["total_qty"] is None  # far: still "not queried"
    assert far["stock_source"] is None


def test_family_search_merge_failure_keeps_null_and_warns(monkeypatch):
    """When the nearby merge itself fails, near hits stay null (not
    zero) and the failure surfaces as a warning."""
    from adapters.family_mart_tw import stock as family_stock
    from adapters.family_mart_tw.stock import FamilyMartError

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [
            {"store_id": "D3", "name": "全家第三店", "address": "高雄市",
             "latitude": 22.6252, "longitude": 120.2855, "chain": "family-mart-tw"},
        ],
    )

    def boom(lat, lng, **kw):
        raise FamilyMartError("upstream down")

    monkeypatch.setattr(family_stock, "nearby_stock", boom)
    hits = family_stock.search_stores(
        "第三", 22.62477, 120.28468, session=FakeSession()
    )
    assert hits[0]["total_qty"] is None
    assert hits[0]["stock_source"] is None
    assert hits.warnings and "merge failed" in hits.warnings[0]


def test_family_store_catalog_hit_with_no_stock_returns_zero_store(monkeypatch):
    """A directory-known store omitted from nearby stock (zero stock)
    returns a zero-stock store, not None/store_not_found."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "get_store",
        lambda store_id, session=None: {
            "store_id": "033915", "name": "全家第三店",
            "address": "高雄市鹽埕區第三路1號",
            "latitude": 22.625015, "longitude": 120.285308,
            "chain": "family-mart-tw",
        } if store_id == "033915" else None,
    )
    session = FakeSession()  # nearby lists 第一店/第二店 only
    store = store_stock("033915", 22.62477, 120.28468, session=session)
    assert store is not None
    assert store["store_id"] == "033915"
    assert store["name"] == "全家第三店"
    assert store["address"] == "高雄市鹽埕區第三路1號"
    assert store["total_qty"] == 0
    assert store["categories"] == []
    assert store["stock_source"] == "live"
    assert store["discount_rate"] == 0.7
    # distance relative to the caller's reference, not zero
    assert store["distance_m"] == family_stock._distance_m(
        22.62477, 120.28468, 22.625015, 120.285308
    )
    assert session.get_calls == []  # no products to price-enrich


def test_family_store_oldpkey_mapping_learned_then_zero_when_sold_out(monkeypatch):
    """Daily-job scenario: query by oldPKey while stocked (mapping is
    learned from the directory by name), then query again sold out —
    must return the zero-stock store, not None."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [{
            "store_id": "022915", "name": "全家第一店",
            "address": "高雄市鹽埕區大仁路59號",
            "latitude": 22.625015, "longitude": 120.285308,
            "chain": "family-mart-tw",
        }],
    )
    stocked = store_stock("007122", 22.62477, 120.28468, session=FakeSession())
    # Learned-by-name mapping canonicalizes the emitted id to pkeynew
    # even when queried by the stock oldPKey.
    assert stocked["store_id"] == "022915"
    assert stocked["total_qty"] == 1

    sold_out_payload = {"code": 1, "data": [TWO_STORES["data"][1]]}  # only 第二店
    store = store_stock(
        "007122", 22.62477, 120.28468, session=FakeSession(sold_out_payload)
    )
    assert store is not None
    assert store["store_id"] == "022915"  # directory id from learned mapping
    assert store["name"] == "全家第一店"
    assert store["total_qty"] == 0
    assert store["stock_source"] == "live"
    assert store["categories"] == []


def test_family_search_learns_oldpkey_mapping_for_later_zero_store(monkeypatch):
    """Search merging a stocked hit records oldPKey->pkeynew; a later
    sold-out store query by oldPKey returns zero instead of None."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [
            {"store_id": "022915", "name": "全家第一店", "address": "高雄市",
             "latitude": 22.625015, "longitude": 120.285308, "chain": "family-mart-tw"},
        ],
    )
    hits = family_stock.search_stores(
        "第一", 22.62477, 120.28468, session=FakeSession()
    )
    assert hits[0]["store_id"] == "022915"  # canonical directory id (merged)

    # The learned mapping also canonicalizes nearby rows for the same
    # store; rows with no known mapping keep their stock id (fallback).
    nearby = nearby_stock(
        22.62477, 120.28468, session=FakeSession(), enrich=False
    )
    nearby_by_name = {s["name"]: s for s in nearby}
    assert nearby_by_name["全家第一店"]["store_id"] == "022915"
    assert nearby_by_name["全家第二店"]["store_id"] == "007123"

    sold_out_payload = {"code": 1, "data": [TWO_STORES["data"][1]]}
    store = store_stock(
        "007122", 22.62477, 120.28468, session=FakeSession(sold_out_payload)
    )
    assert store is not None
    assert store["total_qty"] == 0
    assert store["store_id"] == "022915"


def test_family_nearby_canonicalizes_rows_by_name_when_unlearned(monkeypatch):
    """Fresh cache: nearby rows resolve oldPKey->directory id by name
    instead of emitting the stock id."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [
            {"store_id": "D1", "name": "全家第一店", "address": "高雄市",
             "latitude": 22.625015, "longitude": 120.285308, "chain": "family-mart-tw"},
            {"store_id": "D2", "name": "全家第二店", "address": "高雄市",
             "latitude": 22.625015, "longitude": 120.285308, "chain": "family-mart-tw"},
        ],
    )
    stores = nearby_stock(
        22.62477, 120.28468, session=FakeSession(), enrich=False
    )
    by_name = {s["name"]: s for s in stores}
    assert by_name["全家第一店"]["store_id"] == "D1"
    assert by_name["全家第二店"]["store_id"] == "D2"


def test_family_store_oldpkey_canonical_even_without_cached_mapping(monkeypatch):
    """--no-cache: the id map can neither recall nor persist, but
    by-name directory resolution still canonicalizes a stocked store
    queried by oldPKey."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [{
            "store_id": "022915", "name": "全家第一店",
            "address": "高雄市鹽埕區大仁路59號",
            "latitude": 22.625015, "longitude": 120.285308,
            "chain": "family-mart-tw",
        }],
    )
    monkeypatch.setattr(family_stock, "_recall_id_mapping", lambda _key: None)
    store = store_stock("007122", 22.62477, 120.28468, session=FakeSession())
    assert store is not None
    assert store["store_id"] == "022915"


def test_family_nearby_canonicalizes_with_default_session(monkeypatch):
    """CLI path (no explicit session): by-name resolution must still
    run — regression for the ``session is not None`` guard that made
    it dead code whenever the caller passed ``session=None``."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [
            {"store_id": "D1", "name": "全家第一店", "address": "高雄市",
             "latitude": 22.625015, "longitude": 120.285308, "chain": "family-mart-tw"},
            {"store_id": "D2", "name": "全家第二店", "address": "高雄市",
             "latitude": 22.625015, "longitude": 120.285308, "chain": "family-mart-tw"},
        ],
    )
    monkeypatch.setattr(
        family_stock, "http_client", lambda session=None: FakeSession()
    )
    stores = nearby_stock(22.62477, 120.28468, enrich=False)  # no session=
    by_name = {s["name"]: s for s in stores}
    assert by_name["全家第一店"]["store_id"] == "D1"
    assert by_name["全家第二店"]["store_id"] == "D2"


def test_family_store_oldpkey_canonical_with_default_session(monkeypatch):
    """CLI-path ``store`` by oldPKey with no explicit session still
    canonicalizes via by-name directory resolution."""
    from adapters.family_mart_tw import stock as family_stock

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [{
            "store_id": "022915", "name": "全家第一店",
            "address": "高雄市鹽埕區大仁路59號",
            "latitude": 22.625015, "longitude": 120.285308,
            "chain": "family-mart-tw",
        }],
    )
    monkeypatch.setattr(
        family_stock, "http_client", lambda session=None: FakeSession()
    )
    monkeypatch.setattr(family_stock, "enrich_stores", lambda *a, **kw: None)
    store = store_stock("007122", 22.62477, 120.28468)  # no session=
    assert store is not None
    assert store["store_id"] == "022915"


def test_family_store_oldpkey_resolved_via_specific_query(monkeypatch):
    """Never-learned oldPKey, sold out: the specific OldPKeys query
    supplies store identity, the directory resolves pkeynew+coords,
    and the nearby-all stock query at those coords decides zero."""
    from adapters.family_mart_tw import stock as family_stock

    class SpecificSession(FakeSession):
        def post(self, url, **kwargs):
            body = (kwargs.get("json") or {})
            if body.get("OldPKeys"):
                return super().post(url, **kwargs)  # TWO_STORES incl. 007122 row identity
            sold_out = {"code": 1, "data": [TWO_STORES["data"][1]]}
            return FakeSession(sold_out).post(url, **kwargs)

    monkeypatch.setattr(
        family_stock.family_catalog, "search_stores",
        lambda keyword, session=None: [{
            "store_id": "022915", "name": "全家第一店",
            "address": "高雄市鹽埕區大仁路59號",
            "latitude": 22.625015, "longitude": 120.285308,
            "chain": "family-mart-tw",
        }],
    )
    store = store_stock(
        "007122", 22.62477, 120.28468, session=SpecificSession()
    )
    assert store is not None
    assert store["store_id"] == "022915"
    assert store["name"] == "全家第一店"
    assert store["total_qty"] == 0
    assert store["stock_source"] == "live"


def test_family_store_oldpkey_without_mapping_still_not_found():
    """No learned mapping and not in nearby stock: honest not_found."""
    sold_out_payload = {"code": 1, "data": [TWO_STORES["data"][1]]}
    assert store_stock(
        "007122", 22.62477, 120.28468, session=FakeSession(sold_out_payload)
    ) is None


def test_family_enrichment_uses_short_timeout():
    session = FakeSession(fail_gets=True)
    stores = nearby_stock(22.62477, 120.28468, session=session)
    assert stores  # enrichment failure never fails the stock query
    assert session.timeouts
    assert all(t is not None and t <= 5 for t in session.timeouts)


def test_family_nearby_excludes_zero_stock_before_limit():
    """Nearby lists only stocked stores (both chains aligned): a
    zero-stock store must not consume a --limit slot."""
    zero_store = {
        "oldPKey": "000001", "name": "全家零店", "address": "高雄市",
        "longitude": 120.28531, "latitude": 22.625015, "distance": 10.0,
        "updateDate": "2026-12-11T12:40:02+08:00", "info": [],
    }
    payload = {"code": 1, "data": [zero_store, TWO_STORES["data"][0]]}
    stores = nearby_stock(
        22.62477, 120.28468, session=FakeSession(payload), limit=1, enrich=False
    )
    assert [s["store_id"] for s in stores] == ["007122"]


# ---------------------------------------------------------------------------
# 7-ELEVEN: enrich=False summaries + search limit slicing
# ---------------------------------------------------------------------------


def _seven_nearby_setup(monkeypatch):
    from adapters.seven_eleven_tw import stock as seven_stock

    monkeypatch.setattr(seven_stock, "has_live_credentials", lambda: True)
    monkeypatch.setattr(
        seven_stock, "_post_live",
        lambda *a, **kw: {"element": {"StoreStockItemList": [{
            "StoreNo": "254878", "StoreName": "一零一", "Distance": 42,
            "RemainingQty": 2,
            "CategoryStockItems": [{
                "NodeID": 101, "Name": "飯糰", "RemainingQty": 2,
                "ItemList": [{"ItemName": "鮭魚飯糰", "RemainingQty": 2}],
            }],
        }]}},
    )
    return seven_stock


def test_seven_nearby_excludes_zero_stock_before_limit(monkeypatch):
    """7-ELEVEN nearby must not let zero-stock stores consume limit
    slots (FamilyMart upstream already omits them); the search
    summary path stays unfiltered so zero hits merge as total 0."""
    seven_stock = _seven_nearby_setup(monkeypatch)

    def item(store_no, name, dist, qty):
        return {
            "StoreNo": store_no, "StoreName": name, "Distance": dist,
            "RemainingQty": qty,
            "CategoryStockItems": [{
                "NodeID": 101, "Name": "飯糰", "RemainingQty": qty,
                "ItemList": [{"ItemName": "鮭魚飯糰", "RemainingQty": qty}]
                if qty else [],
            }],
        }

    monkeypatch.setattr(
        seven_stock, "_post_live",
        lambda *a, **kw: {"element": {"StoreStockItemList": [
            item("111111", "零店", 10, 0),
            item("222222", "有貨店", 20, 2),
        ]}},
    )
    stores = seven_stock.nearby_stock(
        25.033, 121.565, session=object(), limit=1, enrich=False
    )
    assert [s["store_id"] for s in stores] == ["222222"]

    summaries = seven_stock._nearby_stock_live(
        25.033, 121.565, object(), 20, enrich=False
    )
    assert [s["store_id"] for s in summaries] == ["111111", "222222"]


def test_seven_nearby_enrich_false_skips_address_and_price(monkeypatch):
    seven_stock = _seven_nearby_setup(monkeypatch)
    calls = {"fill": 0, "price": 0}
    monkeypatch.setattr(
        seven_stock, "_fill_store_info",
        lambda *a, **kw: calls.__setitem__("fill", calls["fill"] + 1),
    )
    monkeypatch.setattr(
        seven_stock, "_enrich_store_prices",
        lambda *a, **kw: calls.__setitem__("price", calls["price"] + 1),
    )
    stores = seven_stock.nearby_stock(25.033, 121.565, session=object(), enrich=False)
    assert len(stores) == 1
    assert stores[0]["address"] is None
    assert calls == {"fill": 0, "price": 0}


def test_seven_store_info_disk_cached_by_store_id(monkeypatch):
    seven_stock = _seven_nearby_setup(monkeypatch)
    fetch_calls = []

    def fake_by_keyword(keyword, **kw):
        fetch_calls.append((keyword, kw.get("timeout")))
        return [{
            "store_id": "262400", "name": "鹽埕",
            "address": "高雄市鹽埕區大仁路137號",
            "latitude": 22.62598, "longitude": 120.283281,
            "chain": "seven-eleven-tw",
        }]

    monkeypatch.setattr(seven_stock, "stores_by_keyword", fake_by_keyword)
    monkeypatch.setattr(seven_stock.auth, "get_access_token", lambda *a, **kw: "tok")

    def bare_store():
        return [{
            "chain": "seven-eleven-tw", "store_id": "262400", "name": "鹽埕",
            "address": None, "latitude": None, "longitude": None,
            "distance_m": None, "categories": [],
        }]

    stores = bare_store()
    seven_stock._fill_store_info(stores, 22.6247842, 120.2847437, http=object(), timeout=20)
    assert stores[0]["address"] == "高雄市鹽埕區大仁路137號"
    # Enrichment deadline: the fill-in lookup must not use the 20s core timeout.
    assert fetch_calls and all(t is not None and t <= 5 for _, t in fetch_calls)

    monkeypatch.setattr(
        seven_stock, "stores_by_keyword",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must hit disk cache")),
    )
    stores2 = bare_store()
    seven_stock._fill_store_info(stores2, 22.6247842, 120.2847437, http=object(), timeout=20)
    assert stores2[0]["address"] == "高雄市鹽埕區大仁路137號"
    assert stores2[0]["latitude"] == 22.62598


def test_seven_search_limit_slices_hits_before_stock_merge(monkeypatch):
    seven_stock = _seven_nearby_setup(monkeypatch)
    monkeypatch.setattr(
        seven_stock, "stores_by_keyword",
        lambda keyword, **kw: [
            {"store_id": "333333", "name": "鹽埕遠店", "address": "高雄市",
             "latitude": 22.66, "longitude": 120.30, "chain": "seven-eleven-tw"},
            {"store_id": "111111", "name": "鹽埕近店", "address": "高雄市",
             "latitude": 22.625, "longitude": 120.285, "chain": "seven-eleven-tw"},
            {"store_id": "222222", "name": "鹽埕中店", "address": "高雄市",
             "latitude": 22.635, "longitude": 120.29, "chain": "seven-eleven-tw"},
        ],
    )
    nearby_kwargs = {}

    def fake_nearby_live(lat, lng, http, timeout, fill_info=True, enrich=True):
        nearby_kwargs["enrich"] = enrich
        nearby_kwargs["fill_info"] = fill_info
        return [{
            "chain": "seven-eleven-tw", "store_id": "111111", "name": "鹽埕近店",
            "address": None, "latitude": None, "longitude": None,
            "distance_m": 50.0, "updated_at": "2026-12-12T13:00:00+08:00",
            "discount_rate": 0.65, "total_qty": 1,
            "categories": [], "stock_source": "live",
        }]

    monkeypatch.setattr(seven_stock, "_nearby_stock_live", fake_nearby_live)
    hits = seven_stock.search_stores(
        "鹽埕", 22.6247842, 120.2847437, session=object(), limit=2,
    )
    # Nearest two directory hits survive; the far hit never reaches merge.
    assert [h["store_id"] for h in hits] == ["111111", "222222"]
    assert nearby_kwargs == {"enrich": False, "fill_info": False}


# ---------------------------------------------------------------------------
# CLI level: nearby two-stage enrichment, search limit forwarding
# ---------------------------------------------------------------------------


def _recording_module(chain, enriched_log):
    def nearby_stock(lat, lng, **kw):
        enrich = kw.get("enrich", True)
        return [{
            "chain": chain, "store_id": f"{chain}-{d}", "name": chain,
            "distance_m": float(d), "total_qty": 1,
            "categories": [{
                "code": "c", "name": "c", "qty": 1,
                "subcategories": [{
                    "code": "s", "name": "s", "qty": 1,
                    "products": [{
                        "code": "p", "name": "飯糰", "qty": 1,
                        "price": 99 if enrich else None,
                        "discounted_price": None, "picture_url": None,
                    }],
                }],
            }],
        } for d in (10, 50)]

    def enrich_stores(stores, lat, lng, **kw):
        for store in stores:
            enriched_log.append(store["store_id"])
            for cat in store["categories"]:
                for sub in cat["subcategories"]:
                    for product in sub["products"]:
                        product["price"] = 77

    return types.SimpleNamespace(
        CHAIN=chain, DISPLAY_NAME=chain,
        nearby_stock=nearby_stock,
        store_stock=lambda *a, **kw: None,
        enrich_stores=enrich_stores,
    )


@pytest.fixture()
def two_fake_chains():
    registry.reset_registry()
    registry._REGISTRY = {}  # isolate from auto-discovered real adapters
    enriched = []
    registry.register_module(_recording_module("aaa-tw", enriched))
    registry.register_module(_recording_module("bbb-tw", enriched))
    yield enriched
    registry.reset_registry()


def test_nearby_all_limit_enriches_only_merged_winners(two_fake_chains, capsys):
    from cli.main import main

    assert main([
        "nearby", "--chain", "all", "--lat", "25.033", "--lng", "121.565",
        "--limit", "2",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    # Both chains returned a 10m store; only those two (the winners)
    # were enriched — the discarded 50m stores cost no enrichment.
    assert sorted(two_fake_chains) == ["aaa-tw-10", "bbb-tw-10"]
    assert [s["store_id"] for s in data["stores"]] == ["aaa-tw-10", "bbb-tw-10"]
    for store in data["stores"]:
        product = store["categories"][0]["subcategories"][0]["products"][0]
        assert product["price"] == 77


def test_search_merge_warning_reaches_payload(capsys):
    """A chain whose stock merge failed returns directory hits plus a
    warning; the CLI payload must carry it (not silent nulls)."""
    from adapters.base import SearchResults

    registry.reset_registry()
    registry._REGISTRY = {}
    registry.register_module(types.SimpleNamespace(
        CHAIN="fake-tw", DISPLAY_NAME="Fake",
        nearby_stock=lambda lat, lng, **kw: [],
        store_stock=lambda *a, **kw: None,
        search_stores=lambda keyword, lat, lng, **kw: SearchResults(
            [{
                "chain": "fake-tw", "store_id": "F1", "name": "Fake 鹽埕",
                "distance_m": 10.0, "total_qty": None, "categories": [],
            }],
            warnings=["Fake: nearby stock merge failed: boom"],
        ),
    ))
    try:
        from cli.main import main

        assert main([
            "search", "fake", "--chain", "fake-tw",
            "--lat", "25.033", "--lng", "121.565",
        ]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["warnings"] == ["Fake: nearby stock merge failed: boom"]
        assert data["stores"][0]["total_qty"] is None
    finally:
        registry.reset_registry()


def test_search_limit_forwarded_to_adapter(capsys):
    registry.reset_registry()
    seen = {}

    def search_stores(keyword, lat, lng, **kw):
        seen.update(kw)
        return [{
            "chain": "fake-tw", "store_id": f"F{d}", "name": "Fake",
            "distance_m": float(d), "total_qty": 0, "categories": [],
        } for d in (300, 100, 200)]

    registry.register_module(types.SimpleNamespace(
        CHAIN="fake-tw", DISPLAY_NAME="Fake",
        nearby_stock=lambda lat, lng, **kw: [],
        store_stock=lambda *a, **kw: None,
        search_stores=search_stores,
    ))
    try:
        from cli.main import main

        assert main([
            "search", "fake", "--chain", "fake-tw",
            "--lat", "25.033", "--lng", "121.565", "--limit", "2",
        ]) == 0
        data = json.loads(capsys.readouterr().out)
        assert seen.get("limit") == 2
        assert [s["store_id"] for s in data["stores"]] == ["F100", "F200"]
    finally:
        registry.reset_registry()
