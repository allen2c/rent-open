import json
from pathlib import Path

import pytest

from rent_open_collector import pipeline
from rent_open_collector.sources import sinyi

FIXTURES = Path(__file__).parent / "fixtures" / "sinyi"


def raw(listing_id: str) -> dict:
    return json.loads((FIXTURES / f"{listing_id}.json").read_text())


@pytest.fixture(autouse=True)
def offline_geocode(monkeypatch):
    monkeypatch.setattr(pipeline.geocode, "locate", lambda address: {
        "lat": 25.05, "lng": 121.55, "matched": address, "precision": "street"})


def test_normalize_whole_flat_with_fee_included():
    draft = sinyi.normalize(raw("C343638"))
    assert draft["id"] == "sinyi-C343638" and draft["url"] == "https://www.sinyi.com.tw/rent/houseno/C343638"
    assert draft["district"] == "內湖區" and draft["address"] == "台北市內湖區康樂街"
    assert draft["location"] and draft["locationSource"] == "sinyi-position" and draft["locationPrecision"] == "street"
    assert draft["rentTwd"] == 36000 and draft["managementFeeIncluded"] is True and draft["totalMonthlyTwd"] == 36000
    assert draft["depositMonths"] == 2
    assert draft["unitKind"] == "whole-unit" and draft["buildingType"] == "mid-rise-with-elevator"
    assert draft["hasElevator"] is True and draft["cookingAllowed"] is True and draft["petsAllowed"] is False
    assert (draft["floor"], draft["totalFloors"], draft["isRooftopAddition"], draft["isBasement"]) == (3, 7, False, False)
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (2, 2, 1)
    assert draft["areaKind"] == "registered" and draft["areaPing"] == 35.66
    assert draft["areaBreakdown"]["indoorPing"] == 20.03
    assert "冰箱" in draft["furniture"] and "電視" not in draft["furniture"]
    assert draft["posterKind"] == "agent" and draft["contact"]["company"] == "信義房屋 東湖店"
    assert draft["updatedAt"] == "2026-09-11T17:54:00+08:00"
    assert draft["photoUrls"][0] == "https://res.sinyi.com.tw/rent/C343638/bigimg/A.JPG"
    assert draft["jevInputs"] == {"layout": "2房2廳1衛", "floor": "3樓/共7樓"}


def test_normalize_partial_rental_and_rooftop_need_review():
    draft = sinyi.normalize(raw("C346964"))
    assert draft["managementFeeTwd"] is None and draft["totalMonthlyTwd"] is None  # 管理費 "--"
    assert draft["isRooftopAddition"] is None  # 含頂樓加蓋(無產權)
    assert draft["unitKind"] is None and draft["areaKind"] == "listed-usable" and draft["areaPing"] == 11.28
    assert len(draft["reviewNotes"]) == 2


def test_normalize_added_room_in_layout():
    draft = sinyi.normalize(raw("C363452"))
    assert draft["managementFeeTwd"] == 1050 and draft["managementFeeIncluded"] is False
    assert draft["totalMonthlyTwd"] == 24050
    assert draft["buildingType"] == "elevator-building"
    assert draft["rooms"] == 1 and "加蓋" in draft["jevInputs"]["layout"]
    assert any("加蓋" in note for note in draft["reviewNotes"])
    assert draft["unitKind"] == "whole-unit" and draft["isIllegalPartition"] is None


def test_added_room_field_alone_needs_review():
    """格局 '1廳1衛' with the only bedroom in the separate 加蓋格局 row must not pass as a whole unit."""
    page = raw("C363452")
    page["detail"]["summary"] = page["detail"]["summary"].replace("(含加蓋 1房)", "")
    draft = sinyi.normalize(page)
    assert any("加蓋格局「1房」" in note for note in draft["reviewNotes"])
    listing = pipeline.finish(draft, page, None, client=None)
    assert listing["isIllegalPartition"] is None
    assert "not-illegal-partition" in listing["criteria"]["unknown"]


def test_layout_counts():
    assert sinyi.parse_layout("1房1衛") == {"rooms": 1, "livingRooms": 0, "bathrooms": 1, "balconies": None}
    assert sinyi.parse_layout("2房2廳1.5衛")["bathrooms"] == 1.5
    assert sinyi.parse_layout("2房1廳")["bathrooms"] is None
    assert sinyi.parse_layout("")["rooms"] is None


def test_management_fee_forms():
    assert sinyi.management_fee("約$1,872元(不含租金內)", "") == (1872, False)
    assert sinyi.management_fee("約$1,500元(已含租金內)", "") == (0, True)
    assert sinyi.management_fee("約$0元(不含租金內)", "") == (None, None)
    assert sinyi.management_fee(None, "管理費、電費") == (0, True)


def test_finish_keeps_review_and_flags():
    listing = pipeline.finish(sinyi.normalize(raw("C343638")), raw("C343638"),
                              {"review": {"status": "contacted", "notes": "x", "rating": 4}}, client=None)
    assert "jevInputs" not in listing and "photoUrls" not in listing
    assert listing["review"]["status"] == "contacted"
    assert listing["hasKitchen"] is True  # 開伙：可 is the fallback without Jev
    assert listing["locationSource"] == "sinyi-position"
    assert "total-monthly-price" not in listing["criteria"]["failed"] + listing["criteria"]["unknown"]
    assert "balcony" in listing["criteria"]["unknown"]  # Sinyi has no balcony field; Jev reads the text


def test_finish_partial_rental_is_unknown_not_failed():
    listing = pipeline.finish(sinyi.normalize(raw("C346964")), raw("C346964"), None, client=None)
    assert {"unit-kind", "not-rooftop-addition", "total-monthly-price"} <= set(listing["criteria"]["unknown"])
    assert len(listing["reviewNotes"]) >= 2


def test_search_path_follows_criteria():
    path = sinyi.search_path("house")
    assert path == "list/Taipei-city/100-103-104-105-106-110-114-115-zip/house-use/t2-type/0-40000-price/"
