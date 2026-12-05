import json
from pathlib import Path

import pytest

from rent_open_collector import pipeline
from rent_open_collector.sources import housefun
from rent_open_collector.sources import source_helpers

FIXTURES = Path(__file__).parent / "fixtures" / "housefun"


def raw(listing_id: str) -> dict:
    return json.loads((FIXTURES / f"{listing_id}.json").read_text())


@pytest.fixture(autouse=True)
def offline_geocode(monkeypatch):
    monkeypatch.setattr(pipeline.geocode, "locate", lambda address: {
        "lat": 25.05, "lng": 121.55, "matched": address, "precision": "street"})


def test_normalize_agent_whole_unit():
    draft = housefun.normalize(raw("2024961"))
    assert draft["id"] == "housefun-2024961"
    assert draft["title"] == "潤泰大湖園/優質舒適安靜社區大廈/含車位"  # 房屋編號 suffix removed
    assert draft["district"] == "內湖區" and draft["address"] == "台北市內湖區康樂街"
    assert draft["location"] and draft["locationSource"] == "housefun-position"
    assert draft["rentTwd"] == 38000 and draft["depositMonths"] == 2
    # 其他費用 lists 管理費 without an amount: paid on top, total unknown
    assert draft["managementFeeIncluded"] is False and draft["managementFeeTwd"] is None
    assert draft["totalMonthlyTwd"] is None
    assert (draft["floor"], draft["totalFloors"]) == (4, 11)
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (3, 2, 2)
    assert draft["buildingType"] == "elevator-building" and draft["hasElevator"] is True
    assert draft["unitKind"] == "whole-unit"
    assert draft["areaPing"] == 36.32 and draft["areaKind"] == "registered"
    assert draft["cookingAllowed"] is True and draft["petsAllowed"] is False
    assert draft["isRooftopAddition"] is False and draft["isBasement"] is False
    assert draft["posterKind"] == "agent"
    assert draft["contact"]["company"] and draft["contact"]["phone"]
    assert draft["updatedAt"] == "2026-10-21T11:13:00+08:00"
    assert len(draft["photoUrls"]) == 15
    assert all("/ShowPic/1024/0/" in url for url in draft["photoUrls"])
    assert draft["jevInputs"] == {"layout": "3房(室)2廳2衛", "floor": "4/11"}
    assert "冷氣" in draft["appliances"] and draft["description"]


def test_normalize_no_description_and_commercial_use():
    draft = housefun.normalize(raw("1946187"))
    assert draft["description"] == ""  # this page has no 屋況說明 section
    assert draft["legalUse"] == "商業用"
    assert draft["managementFeeTwd"] == 0 and draft["totalMonthlyTwd"] == draft["rentTwd"]  # 其他費用：無
    assert draft["minimumLease"] == "12個月"


def test_normalize_landlord_without_map_pin():
    draft = housefun.normalize(raw("2024214"))
    assert draft["posterKind"] == "landlord"
    assert draft["location"] is None and draft["locationSource"] is None  # CoordinateX/Y are '0'
    assert draft["address"] == "台北市中山區遼寧街45巷"  # house number and floor scrubbed from the fixture
    assert draft["unitKind"] == "independent-suite"
    # 透天厝 with 電梯 unticked: no elevator (fails), not unknown
    assert draft["buildingType"] == "townhouse" and draft["hasElevator"] is False
    # '1房(室)0廳0衛': 0衛 is the form's empty default
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (1, 0, None)


def test_fetch_details_records_taken_down_listing(tmp_path, monkeypatch):
    import httpx
    item = {"id": "77", "title": "t", "rentTwd": 20000, "address": "台北市大安區某路"}
    monkeypatch.setattr(housefun, "raw_dir", lambda source: tmp_path / "raw")
    monkeypatch.setattr(source_helpers, "DATA", tmp_path)
    monkeypatch.setattr(housefun, "read_json", lambda path, default=None: (
        {"items": {"77": item}} if path.name == "latest-list.json" else
        json.loads(path.read_text()) if path.exists() else default))
    calls = []

    class FakeClient:
        def get(self, url):
            calls.append(url)
            return httpx.Response(200, request=httpx.Request("GET", "https://rent.housefun.com.tw/noobject.aspx"))

    monkeypatch.setattr(housefun, "client", lambda: FakeClient())
    assert housefun.fetch_details(10, 72) == 0
    saved = json.loads((tmp_path / "cache" / "housefun-unavailable.json").read_text())
    assert saved["77"]["listEntry"] == source_helpers.entry_hash(item)
    assert not (tmp_path / "raw").exists()  # nothing written where the pipeline expects listings
    housefun.fetch_details(10, 72)
    assert len(calls) == 1  # not re-requested on the next run


def test_finish_keeps_review_and_flags_commercial_use():
    listing = pipeline.finish(housefun.normalize(raw("1946187")), raw("1946187"),
                              {"review": {"status": "contacted", "notes": "x", "rating": 4}}, client=None)
    assert "jevInputs" not in listing and "photoUrls" not in listing
    assert listing["review"]["status"] == "contacted"
    assert listing["nonResidentialUse"] is True and "residential-use" in listing["criteria"]["unknown"]
    assert listing["criteria"]["failed"] == []


def test_finish_geocodes_missing_pin_and_unknown_fee():
    listing = pipeline.finish(housefun.normalize(raw("2024214")), raw("2024214"), None, client=None)
    assert listing["locationSource"] == "nominatim-address"
    assert listing["commute"]["approximate"] is True
    agent = pipeline.finish(housefun.normalize(raw("2024961")), raw("2024961"), None, client=None)
    assert "total-monthly-price" in agent["criteria"]["unknown"]


def test_list_parsing_skips_promoted_slot():
    article = ('<article class="DataList both"><div class="Data"><h3 class="title"><a href="/rent/house/123/" '
               'title="測試"></a></h3><address class="addr">台北市大安區某路</address>'
               '<span class="level">2房(室)1廳1衛</span><span class="pattern">樓層：3 / 7</span></div>'
               '<li class="InfoList"><span class="title">租金：</span><span class="infos num">30,000 元/月</span></li>'
               '<li class="InfoList"><span class="infos">房東：某房東</span></li>'
               '<a href="/search/map.aspx?LatLng=25.03,121.54">看地圖</a></article>')
    promoted = article.replace('class="DataList both"', 'class="DataL1st"').replace("123", "999")
    items = housefun.parse_list(article + promoted, "大安區", "1")
    assert [i["id"] for i in items] == ["123"]
    assert items[0]["rentTwd"] == 30000 and items[0]["floor"] == "3 / 7"
    assert (items[0]["lat"], items[0]["lng"]) == (25.03, 121.54) and items[0]["posterRole"] == "房東"


def test_search_conditions_follow_criteria():
    conditions = housefun.search_conditions("大安區", "2", 1)
    assert conditions["AreaId"] == "5" and conditions["PriceH"] == "40000" and conditions["PurposeID"] == "2"
    assert housefun.decode(housefun.encode("台北市")) == "台北市"
