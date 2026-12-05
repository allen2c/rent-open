import json
from datetime import date
from pathlib import Path

import pytest

from rent_open_collector import pipeline
from rent_open_collector.sources import zuyou_rental_platform as source

FIXTURES = Path(__file__).parent / "fixtures" / "zuyou-rental-platform"


def raw(slug: str) -> dict:
    return json.loads((FIXTURES / f"{slug}.json").read_text())


@pytest.fixture(autouse=True)
def offline_geocode(monkeypatch):
    monkeypatch.setattr(pipeline.geocode, "locate", lambda address: {
        "lat": 25.05, "lng": 121.55, "matched": address, "precision": "street"})


def test_normalize_whole_flat():
    draft = source.normalize(raw("nanjing-jiankang-lab"))
    assert draft["id"] == "zuyou-rental-platform-nanjing-jiankang-lab"
    assert draft["url"] == "https://www.zuyou.com.tw/houses/nanjing-jiankang-lab"
    assert draft["district"] == "松山區" and draft["address"].startswith("台北市松山區南京東路四段")
    assert draft["location"] == {"lat": 25.0530038, "lng": 121.5550087}
    assert draft["locationSource"] == "zuyou-rental-platform-position" and draft["locationPrecision"] == "exact"
    assert draft["rentTwd"] == 34000 and draft["depositMonths"] == 2.0
    # no 管理費 row: unknown, not zero
    assert draft["managementFeeTwd"] is None and draft["managementFeeIncluded"] is None
    assert draft["totalMonthlyTwd"] is None
    assert draft["unitKind"] == "whole-unit"
    assert (draft["floor"], draft["totalFloors"]) == (4, 4)
    assert (draft["rooms"], draft["bathrooms"], draft["balconies"]) == (2, 1, 1)
    assert draft["areaPing"] == 15.7 and draft["areaKind"] == "listed-usable"
    # no 電梯 badge is not a "no": unknown
    assert draft["hasElevator"] is None and draft["buildingType"] is None
    assert draft["hasBalcony"] is True and draft["hasKitchen"] is True
    assert draft["cookingAllowed"] is True  # 可開伙(非明火)
    assert draft["petsAllowed"] is True
    assert draft["minimumLease"] == "12 個月"
    assert draft["livingRooms"] is None  # only 兩房格局 is stated, no 廳 count
    # pets add NT$1,500 a month: surfaced, not folded into the rent
    assert any(note.startswith("寵物") and "1,500" in note for note in draft["reviewNotes"])
    assert "可立即入住" in draft["sourceTags"]
    assert draft["posterKind"] == "management-company" and draft["contact"]["company"] == "雙北租寓"
    assert draft["jevInputs"] == {"layout": "2房間 1浴室 1陽台", "floor": "4F / 4F"}
    assert draft["photoUrls"][0].startswith("https://www.zuyou.com.tw/rails/active_storage/representations/redirect/")
    assert "證照" not in (draft["description"] or "")


def test_normalize_rooftop_addition_from_special_floor_checklist():
    draft = source.normalize(raw("little-yong-kang-laboratory"))
    # "6F / 5F" and the single-quoted 特殊樓層 block ticks 頂樓加蓋
    assert source.checklist(raw("little-yong-kang-laboratory")["detail"]["details"])["特殊樓層"] == ["頂樓加蓋"]
    assert draft["floor"] == 6 and draft["totalFloors"] is None
    assert draft["isRooftopAddition"] is True and draft["isBasement"] is False
    assert any("特殊樓層" in note for note in draft["reviewNotes"])
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (1, 1, 1)  # 1房1廳1衛
    assert draft["petsAllowed"] is False  # 不可養寵物
    assert draft["contact"]["phone"]


def test_normalize_room_in_shared_flat():
    draft = source.normalize(raw("jiang-ning-a01-lab"))
    # 套雅房 with a 套房 row in the rent table: a suite in a flat let room by room
    assert draft["unitKind"] == "shared-suite"
    assert draft["rentTwd"] == 20000
    assert draft["district"] is None  # 新北市: not a Taipei district


def test_finish_flags_rooftop_and_keeps_site_position():
    listing = pipeline.finish(source.normalize(raw("little-yong-kang-laboratory")),
                              raw("little-yong-kang-laboratory"), None, client=None)
    assert listing["locationSource"] == "zuyou-rental-platform-position"
    assert "not-rooftop-addition" in listing["criteria"]["failed"]
    assert "photoUrls" not in listing and listing["photos"][0]["localPath"] is None


def test_finish_whole_flat_needs_only_unknowns():
    listing = pipeline.finish(source.normalize(raw("nanjing-jiankang-lab")), raw("nanjing-jiankang-lab"), None, client=None)
    assert listing["criteria"]["failed"] == []
    assert "total-monthly-price" in listing["criteria"]["unknown"]


def test_list_cards_filter_taipei_districts_and_budget():
    page = (
        '<script>window.gon={};gon.datas={"台北市大安區永康街1號5樓":[{"token":"a","title":"A","longitude":"121.53",'
        '"latitude":"25.03","slug":"a-lab"}],"新北市板橋區江寧路1號":[{"token":"b","title":"B","longitude":"121.47",'
        '"latitude":"25.03","slug":"b-lab"}]};\n</script>'
        '<div class="house-card map-js-house-item" id="a-lab" data-house-id="a" data-house-name="A">'
        '<div class="house-basic__icon-text house-basic__icon-text--short"> 5F / 5F </div>'
        '<div class="house-basic__icon-text"> NT$36000 / 月 </div></div>'
        '<div class="house-card map-js-house-item" id="b-lab" data-house-id="b" data-house-name="B">'
        '<div class="house-basic__icon-text"> NT$14000~17500 / 月 </div></div>'
    )
    cards = source.parse_cards(page)
    assert cards["a-lab"]["address"] == "台北市大安區永康街1號5樓" and cards["a-lab"]["floor"] == "5F / 5F"
    assert (cards["b-lab"]["rentMin"], cards["b-lab"]["rentMax"]) == (14000, 17500)
    assert source.plausible(cards["a-lab"], {"大安區"}, 40000)
    assert not source.plausible(cards["a-lab"], {"大安區"}, 30000)
    assert not source.plausible(cards["b-lab"], {"大安區"}, 40000)


def test_special_floor_checklist_alone_marks_rooftop():
    fixture = raw("little-yong-kang-laboratory")
    fixture["listItem"] = {**fixture["listItem"], "floor": "5F / 5F", "title": "X"}
    fixture["detail"] = {**fixture["detail"], "header": "", "about": ""}
    draft = source.normalize(fixture)
    assert draft["floor"] == 5 and draft["isRooftopAddition"] is True


def test_checklist_reads_both_quote_styles():
    details = (
        '<div class="house-content__detail"><div class="house-content__detail-header">住客規定</div>'
        '<span class="house-content__details__text">不可開伙</span></div>'
        "<div class='house-content__detail'><div class='house-content__detail-header'>特殊樓層</div>"
        "<div class='house-content__details__text pl-1'> 地下室 </div></div>"
    )
    assert source.checklist(details) == {"住客規定": ["不可開伙"], "特殊樓層": ["地下室"]}


def test_vacancy_date_in_future_means_occupied():
    assert source.vacancy("2027/04/16 租約到期", date(2026, 11, 6)) == ("2027-04-16", True)
    assert source.vacancy("可立即入住", date(2026, 11, 6)) == (None, None)
