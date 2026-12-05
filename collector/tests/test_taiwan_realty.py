import json
from pathlib import Path

import pytest

from rent_open_collector import listing_rules, pipeline
from rent_open_collector.sources import taiwan_realty

FIXTURES = Path(__file__).parent / "fixtures" / "taiwan-realty"


def raw(listing_id: str) -> dict:
    return json.loads((FIXTURES / f"{listing_id}.json").read_text())


@pytest.fixture
def geocoded(monkeypatch):
    calls = []

    def locate(address):
        calls.append(address)
        return {"lat": 25.0826, "lng": 121.5866, "precision": "street"}
    monkeypatch.setattr(pipeline.geocode, "locate", locate)
    return calls


@pytest.fixture
def no_geocode(monkeypatch):
    def fail(address):
        raise AssertionError(f"listing has coordinates; should not geocode {address}")
    monkeypatch.setattr(pipeline.geocode, "locate", fail)


def test_normalize_mid_rise_flat():
    draft = taiwan_realty.normalize(raw("TA22309071"))
    assert draft["id"] == "taiwan-realty-TA22309071"
    assert draft["url"] == "https://www.twhg.com.tw/rent/TA22309071"
    assert draft["district"] == "中山區" and draft["address"] == "台北市中山區民生東路一段"
    assert draft["locationSource"] == "taiwan-realty-position" and draft["locationPrecision"] == "street"
    assert draft["rentTwd"] == 38000 and draft["depositMonths"] == 2.0
    assert draft["managementFeeTwd"] is None and draft["totalMonthlyTwd"] == 38000
    assert "管委會" in draft["reviewNotes"][0]
    assert draft["unitKind"] == "whole-unit" and draft["buildingType"] == "mid-rise-with-elevator"
    assert draft["hasElevator"] is True
    assert (draft["floor"], draft["totalFloors"]) == (5, 10)
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (2, 1, 1)
    assert draft["areaPing"] == 15.32 and draft["areaKind"] == "registered" and draft["areaBreakdown"] is None
    assert draft["buildingAgeYears"] == 30.0 and draft["facing"] == "座北朝南"
    assert draft["petsAllowed"] is False and draft["isDarkRoom"] is False
    assert draft["isRooftopAddition"] is False and draft["isBasement"] is False
    assert "冰箱" in draft["appliances"] and "沙發" in draft["furniture"] and "其他" not in draft["furniture"]
    assert draft["hasKitchen"] is True  # 流理台 listed
    assert draft["hasBalcony"] is None  # key points do not mention 陽台
    assert draft["posterKind"] == "agent" and draft["contact"]["company"]
    assert draft["legalUse"] is None
    assert draft["photoUrls"][0].startswith("https://img.twhg.com.tw/") and len(draft["photoUrls"]) == 15
    assert draft["jevInputs"] == {"layout": "2房1廳1衛", "floor": "5F/10F"}


def test_suite_without_agent_and_deposit():
    draft = taiwan_realty.normalize(raw("TA22503210"))
    assert draft["unitKind"] == "independent-suite" and draft["buildingType"] == "walk-up-apartment"
    assert draft["hasElevator"] is False and draft["depositMonths"] is None  # 面議
    assert draft["petsAllowed"] is None and draft["reviewNotes"] == []
    assert draft["contact"]["name"] is None and draft["contact"]["phone"]
    assert draft["hasBalcony"] is True  # key points: 獨立陽台
    assert draft["description"].endswith("使用限制：不限性別")


def test_has_balcony():
    assert taiwan_realty.has_balcony("格局方正、獨立陽台", None) is True
    assert taiwan_realty.has_balcony("無陽台，採光佳", None) is False
    assert taiwan_realty.has_balcony("", 1) is True
    assert taiwan_realty.has_balcony("採光佳", None) is None


def test_usage_restrictions_reach_occupancy_rule():
    data = raw("TA22309071")  # title has no occupancy limit
    data["detail"] = {**data["detail"], "usage_restrictions": "不可養寵物,限女"}
    draft = taiwan_realty.normalize(data)
    assert "使用限制：不可養寵物,限女" in draft["description"] and draft["petsAllowed"] is False
    listing_rules.apply_text_rules(draft)
    assert any("限女" in note for note in draft["reviewNotes"])


def test_floor_text():
    assert taiwan_realty.floor_text("3-3/7樓") == "3F/7F"
    assert taiwan_realty.floor_text("1-2/5樓") == "1F/5F"
    assert taiwan_realty.floor_text("B1-B1/5樓") == "B1/5F"
    assert taiwan_realty.floor_text("-") is None


def test_plausible_filters_usage_district_and_budget():
    base = {"zone": "中山區", "usages": [1], "current_price": 38000}
    assert taiwan_realty.plausible(base)
    assert not taiwan_realty.plausible({**base, "usages": [3]})
    assert not taiwan_realty.plausible({**base, "zone": "萬華區"})
    assert not taiwan_realty.plausible({**base, "current_price": 400000})


def test_finish_without_coordinates_geocodes(geocoded):
    listing = pipeline.finish(taiwan_realty.normalize(raw("TA22315070")), raw("TA22315070"), None, client=None)
    assert geocoded == ["台北市內湖區內湖路三段"]
    assert listing["locationSource"] == "nominatim-address" and listing["commute"]["approximate"]
    assert "jevInputs" not in listing and "photoUrls" not in listing
    assert "elevator" in listing["criteria"]["failed"]


def test_finish_keeps_review(no_geocode):
    listing = pipeline.finish(taiwan_realty.normalize(raw("TA22309071")), raw("TA22309071"),
                              {"review": {"status": "contacted", "notes": "x", "rating": 4}}, client=None)
    assert listing["review"]["status"] == "contacted"
    assert listing["photos"][0]["localPath"] is None
    assert listing["isIllegalPartition"] is False  # whole unit, source says nothing
    assert "total-monthly-price" not in listing["criteria"]["failed"]
    assert listing["commute"] and not listing["commute"].get("approximate")
