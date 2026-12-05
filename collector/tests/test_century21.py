import json
from pathlib import Path

import pytest

from rent_open_collector import pipeline
from rent_open_collector.sources import century21

FIXTURES = Path(__file__).parent / "fixtures" / "century21"


def raw(listing_id: str) -> dict:
    return json.loads((FIXTURES / f"{listing_id}.json").read_text())


@pytest.fixture(autouse=True)
def offline_geocode(monkeypatch):
    monkeypatch.setattr(pipeline.geocode, "locate", lambda address: {
        "lat": 25.03, "lng": 121.57, "matched": address, "precision": "street"})


def test_normalize_suite_with_registered_balcony():
    draft = century21.normalize(raw("7637774"))
    assert draft["id"] == "century21-7637774" and draft["url"] == "https://www.century21.com.tw/rentpage/7637774"
    assert draft["title"] == "信義電梯大套房(租38)"
    assert draft["address"] == "臺北市信義區信義路五段" and draft["district"] == "信義區"
    assert draft["location"] is None and draft["locationSource"] is None  # no coordinates on the site
    assert draft["rentTwd"] == 19000 and draft["managementFeeTwd"] == 1100 and draft["managementFeeIncluded"] is False
    assert draft["totalMonthlyTwd"] == 20100 and draft["depositMonths"] is None
    assert draft["unitKind"] == "independent-suite" and draft["buildingType"] == "mid-rise-with-elevator"
    assert draft["hasElevator"] is True and draft["hasBalcony"] is True  # 謄本 附屬建物 陽台 1.29 坪
    assert (draft["floor"], draft["totalFloors"], draft["isRooftopAddition"], draft["isBasement"]) == (4, 10, False, False)
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (1, 0, 1)
    assert draft["areaKind"] == "registered" and draft["areaPing"] == 12.03
    assert draft["areaBreakdown"] == {"mainBuildingPing": 7.13, "accessoryBuildingPing": 1.52,
                                      "commonAreaPing": 3.37, "indoorPing": 8.65}
    assert draft["legalUse"] == "住家用" and draft["buildingAgeYears"] == 32.3 and draft["parking"] == "無車位"
    assert draft["cookingAllowed"] is None and draft["petsAllowed"] is None
    assert draft["posterKind"] == "agent" and draft["contact"]["company"] == "21世紀不動產 信義101加盟店"
    assert "全聯超市" in draft["description"]
    assert draft["photoUrls"][0].startswith("https://www.century21.com.tw/uploads/H079/7637774/Ai.jpg")
    assert len(draft["photoUrls"]) == 5
    assert draft["jevInputs"] == {"layout": "1房(室)1衛", "floor": "4 樓 / 10 樓"}


def test_normalize_without_transcript_leaves_balcony_unknown():
    draft = century21.normalize(raw("7523999"))
    assert draft["rentTwd"] == 40000 and draft["totalMonthlyTwd"] == 42201
    assert draft["buildingType"] == "elevator-building" and (draft["floor"], draft["totalFloors"]) == (14, 14)
    assert draft["hasBalcony"] is None  # 附屬建物 1.15 坪 but no 謄本 rows saying what it is
    assert draft["areaBreakdown"]["indoorPing"] == 9.61 and draft["legalUse"] is None
    assert draft["nearestTransit"] == {"name": "台北101/世貿站", "meters": None}


def test_normalize_storefront_with_price_cut():
    draft = century21.normalize(raw("7614564"))
    assert draft["rentTwd"] == 38000 and draft["managementFeeTwd"] is None and draft["totalMonthlyTwd"] is None
    assert draft["legalUse"] == "店鋪" and draft["facing"] == "南"
    assert draft["areaBreakdown"] == {"mainBuildingPing": 5.72, "indoorPing": 5.72}
    assert any("原價 40,000" in note for note in draft["reviewNotes"])
    assert any("店面" in note for note in draft["reviewNotes"])
    assert draft["isStorefront"] is True  # 類型/現況 電梯大樓 [店面]
    listing = pipeline.finish(draft, raw("7614564"), None, client=None)
    assert listing["isStorefront"] is True and "not-storefront" in listing["criteria"]["failed"]
    assert listing["nonResidentialUse"] is True and "residential-use" in listing["criteria"]["unknown"]


def test_finish_offline_suite():
    page = raw("7637774")
    listing = pipeline.finish(century21.normalize(page), page, None, client=None)
    assert listing["locationSource"] == "nominatim-address" and listing["commute"]["approximate"] is True
    assert listing["photos"][0]["localPath"] is None and "photoUrls" not in listing
    assert listing["isStorefront"] is False and listing["nonResidentialUse"] is False
    assert "total-monthly-price" not in listing["criteria"]["failed"]
    assert "elevator" not in listing["criteria"]["unknown"] and "balcony" not in listing["criteria"]["unknown"]


def test_list_filter_and_card_parsing():
    card = ('<a href="https://www.century21.com.tw/rentpage/7637774" class="object_img"></a>'
            '<div class="list_info_name"><a href="#">信義電梯大套房(租38)</a></div>'
            '<div class="new-price">19,000<span>元/月</span></div>'
            '<div class="icon d-flex"><i class="fas fa-map-marker-alt"></i></div><span>台北市信義區信義路五段</span>'
            '<div class="icon d-flex"><i class="fas fa-home"></i></div>'
            '<span class="d-none d-md-block">電梯華廈 [住宅]</span><span>1房(室)1衛</span><span>12.03坪</span>'
            '<span class="d-none d-md-block">4 樓 / 10 樓</span><span>32.3 年</span></div>')
    item = century21.parse_card(card)
    assert item == {"id": "7637774", "title": "信義電梯大套房(租38)", "community": None, "price": 19000,
                    "originalPrice": None, "address": "台北市信義區信義路五段", "kind": "電梯華廈 [住宅]",
                    "status": "住宅", "layout": "1房(室)1衛", "areaPing": 12.03, "floor": "4 樓 / 10 樓",
                    "buildingAgeYears": 32.3}
    assert century21.plausible(item, 40000)
    assert not century21.plausible({**item, "status": "店面"}, 40000)
    assert not century21.plausible({**item, "title": "總站雅房(租11)"}, 40000)
    assert not century21.plausible({**item, "price": 45000}, 40000)


def test_floor_spans_and_rooftop():
    assert century21.floor_text("1--1 樓 / 7 樓") == "1F/7F"
    assert century21.floor_text("B1 樓 / 12 樓") == "B1/12F"
    page = raw("7637774")
    page["detail"]["object"] = page["detail"]["object"].replace("4 樓 / 10 樓", "11 樓 / 10 樓")
    draft = century21.normalize(page)
    assert draft["isRooftopAddition"] is True and any("頂樓加蓋" in note for note in draft["reviewNotes"])


def test_unit_kind_from_title_and_layout():
    one = {"rooms": 1, "livingRooms": 0}
    assert century21.unit_kind("吳興漂亮美寓", {"rooms": 3, "livingRooms": 2}) == "whole-unit"
    assert century21.unit_kind("內湖國中套房B室", one) is None
    assert century21.unit_kind("總站雅房", {"rooms": 3, "livingRooms": 2}) == "room"
    assert century21.unit_kind("YES世貿", one) == "independent-suite"
    # the layout wins over a 套房 in the title of a whole flat
    assert century21.unit_kind("大安三房含套房", {"rooms": 3, "livingRooms": 2}) == "whole-unit"
    assert century21.unit_kind("信義套房", {"rooms": 1, "livingRooms": 1}) == "whole-unit"
    assert century21.unit_kind("開放式套房", {"rooms": 0, "livingRooms": 0}) == "independent-suite"
    assert century21.unit_kind("精緻套房", {"rooms": None, "livingRooms": None}) is None
