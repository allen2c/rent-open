import json
from pathlib import Path

import pytest

from rent_open_collector import pipeline
from rent_open_collector.sources import hbhousing

FIXTURES = Path(__file__).parent / "fixtures" / "hbhousing"


def raw(listing_id: str) -> dict:
    return json.loads((FIXTURES / f"{listing_id}.json").read_text())


@pytest.fixture(autouse=True)
def offline_geocode(monkeypatch):
    def fail(address):
        raise AssertionError(f"hbhousing gives coordinates; should not geocode {address}")
    monkeypatch.setattr(pipeline.geocode, "locate", fail)


def test_normalize_whole_flat():
    draft = hbhousing.normalize(raw("WR82706"))
    assert draft["id"] == "hbhousing-WR82706"
    assert draft["url"] == "https://www.hbhousing.com.tw/detail?sn=WR82706"
    assert draft["district"] == "大安區" and draft["address"] == "台北市大安區市民大道三段"
    assert draft["locationSource"] == "hbhousing-position" and draft["locationPrecision"] == "street"
    assert draft["rentTwd"] == 39500 and draft["depositMonths"] == 2.0
    assert draft["unitKind"] == "whole-unit" and draft["buildingType"] == "elevator-building"
    assert draft["hasElevator"] is True
    assert (draft["floor"], draft["totalFloors"]) == (9, 13)
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (2, 1, 1)
    assert draft["areaPing"] == 16.1 and draft["areaKind"] == "registered"
    assert draft["areaBreakdown"]["buildingPingExcludingCommon"] == 9.69
    assert draft["facing"] == "座西朝東"
    assert draft["nearestTransit"] == {"name": "忠孝新生", "meters": 314}
    assert draft["posterKind"] == "agent" and draft["contact"]["phone"]
    assert draft["photoUrls"][0].startswith("https://img.hbhousing.com.tw/") and len(draft["photoUrls"]) == 12
    assert draft["jevInputs"] == {"layout": "2房(室)1廳1衛", "floor": "9F/13F"}


def test_fee_per_ping_leaves_total_unknown():
    draft = hbhousing.normalize(raw("WR82706"))
    assert draft["managementFeeTwd"] is None and draft["totalMonthlyTwd"] is None
    assert "每坪 150 元" in draft["reviewNotes"][0]


def test_suite_with_fee_balcony_and_house_rules():
    draft = hbhousing.normalize(raw("WR88928"))
    assert draft["unitKind"] == "independent-suite" and draft["buildingType"] == "mid-rise-with-elevator"
    assert draft["managementFeeTwd"] == 700 and draft["managementFeeIncluded"] is False
    assert draft["totalMonthlyTwd"] == 28700
    assert draft["hasBalcony"] is True and draft["cookingAllowed"] is True and draft["petsAllowed"] is True
    assert draft["legalUse"] == "住家用"
    assert "冰箱" in draft["appliances"] and draft["furniture"]


def test_finish_over_budget_and_no_pets_text():
    listing = pipeline.finish(hbhousing.normalize(raw("WR89365")), raw("WR89365"), None, client=None)
    assert "jevInputs" not in listing and "photoUrls" not in listing
    assert listing["totalMonthlyTwd"] == 42285
    assert "total-monthly-price" in listing["criteria"]["failed"]
    assert listing["petsAllowed"] is False and listing["cookingAllowed"] is False
    assert listing["commute"] and not listing["commute"].get("approximate")


def test_finish_keeps_review():
    listing = pipeline.finish(hbhousing.normalize(raw("WR88928")), raw("WR88928"),
                              {"review": {"status": "contacted", "notes": "x", "rating": 4}}, client=None)
    assert listing["review"]["status"] == "contacted"
    assert listing["photos"][0]["localPath"] is None
    assert "total-monthly-price" not in listing["criteria"]["failed"]


def test_decode_nuxt_data_revives_references():
    html = ('<script type="application/json" id="__NUXT_DATA__">'
            '[["ShallowReactive",1],{"data":2},["ShallowReactive",3],{"k":4},{"sn":5,"rent":6,"tags":7},'
            '"WR1",3.5,["Set",5]]</script>')
    assert hbhousing.page_data(html, "rent") == {"sn": "WR1", "rent": 3.5, "tags": ["WR1"]}


def test_list_path_and_filter_follow_criteria():
    assert hbhousing.list_path() == "/renthouse/台北市/100-103-104-105-106-110-114-115/elevator-mansion-style/4-down-price/apartment-cottage-type"
    item = {"sn": "X", "doorplate": "中山區松江路", "type": "住宅", "price": 4}
    assert hbhousing.plausible(item)
    assert not hbhousing.plausible({**item, "price": 4.2})
    assert not hbhousing.plausible({**item, "type": "分租套房"})
    assert not hbhousing.plausible({**item, "doorplate": "萬華區西園路"})


def test_legal_use_comes_from_type_not_land_zoning():
    assert hbhousing.normalize(raw("WR89365"))["legalUse"] == "集合住宅"  # landType 住宅用地 is zoning
    assert hbhousing.legal_use("商業用") == "商業用"
    listing = pipeline.finish(hbhousing.normalize(raw("WR87136")), raw("WR87136"), None, client=None)
    assert listing["legalUse"] == "一般事務所" and listing["nonResidentialUse"] is True
    assert "residential-use" in listing["criteria"]["unknown"]


def test_layout_only_in_special_text():
    draft = hbhousing.normalize(raw("WR84837"))  # room/hall/bath all 0, special 1+1房2廳1衛
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (2, 2, 1)
    draft = hbhousing.normalize(raw("WR84952"))  # OPEN/1衛: room count not stated
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (None, None, 1)


def test_managed_building_without_fee_gets_note():
    draft = hbhousing.normalize(raw("WR84837"))  # 24小時管理, manageFee null
    assert draft["managementFeeTwd"] is None and draft["totalMonthlyTwd"] == draft["rentTwd"]
    assert any("24小時管理" in note for note in draft["reviewNotes"])
