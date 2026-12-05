import json
from pathlib import Path

import pytest

from rent_open_collector import pipeline
from rent_open_collector.sources import chinatrust_housing
from rent_open_collector.sources import source_helpers

FIXTURES = Path(__file__).parent / "fixtures" / "chinatrust-housing"


def raw(listing_id: str) -> dict:
    return json.loads((FIXTURES / f"{listing_id}.json").read_text())


@pytest.fixture(autouse=True)
def offline_geocode(monkeypatch):
    monkeypatch.setattr(pipeline.geocode, "locate", lambda address: {
        "lat": 25.05, "lng": 121.55, "matched": address, "precision": "street"})


def test_normalize_own_listing():
    draft = chinatrust_housing.normalize(raw("C0374415"))
    assert draft["id"] == "chinatrust-housing-C0374415"
    assert draft["url"] == "https://rent.cthouse.com.tw/housing/C0374415.html"
    assert draft["district"] == "松山區" and draft["address"] == "臺北市松山區八德路4段"
    assert draft["location"] == {"lat": 25.0513266157, "lng": 121.578637681}
    assert draft["locationSource"] == "chinatrust-housing-position" and draft["locationPrecision"] == "street"
    assert (draft["rentTwd"], draft["managementFeeTwd"], draft["totalMonthlyTwd"]) == (30000, 1285, 31285)
    assert draft["managementFeeIncluded"] is False and draft["depositMonths"] == 2
    assert draft["unitKind"] == "whole-unit" and draft["buildingType"] == "elevator-building"
    assert draft["hasElevator"] is True
    assert (draft["floor"], draft["totalFloors"]) == (6, 10)
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (1, 1, 1)
    assert draft["areaPing"] == 12.85 and draft["areaKind"] == "registered"
    # own listings use -1 for blank, so 0 is a real "no"
    assert draft["cookingAllowed"] is True and draft["petsAllowed"] is False
    assert draft["isRooftopAddition"] is False and draft["isBasement"] is False
    assert draft["posterKind"] == "agent" and draft["postedAt"]
    assert draft["contact"]["phone"] and draft["contact"]["name"] == "中信房屋 忠孝延吉加盟店"
    assert len(draft["photoUrls"]) == 13 and draft["photoUrls"][0].startswith("https://media.cthouse.com.tw/")
    assert draft["jevInputs"] == {"layout": "1+1房1廳1衛浴", "floor": "6F/10F"}
    assert draft["sourceTags"] == ["近捷運站", "近學校", "近公車站"]


def test_fee_per_ping_uses_stated_area():
    draft = chinatrust_housing.normalize(raw("C0374580"))
    assert draft["unitKind"] == "independent-suite" and draft["buildingType"] == "mid-rise-with-elevator"
    assert draft["hasElevator"] is None  # 華廈 alone does not say
    assert draft["managementFeeTwd"] == round(150 * 14.75)
    assert draft["totalMonthlyTwd"] == 34000 + round(150 * 14.75)
    assert draft["cookingAllowed"] is None and draft["petsAllowed"] is None  # -1: not stated


def test_repost_zeros_are_unknown():
    draft = chinatrust_housing.normalize(raw("OH5743531"))
    # the description says 「管理費每坪150元」 while the field says 0: a blank, not "free"
    assert draft["managementFeeTwd"] is None and draft["totalMonthlyTwd"] is None
    # the page prints 「開伙：不接受」「寵物：不接受」: taken as stated
    assert draft["cookingAllowed"] is False and draft["petsAllowed"] is False
    assert draft["balconies"] is None and draft["hasBalcony"] is None
    assert draft["depositMonths"] == 2
    assert draft["postedAt"] is None  # reposts get a fresh OpenTime daily
    assert (draft["floor"], draft["totalFloors"], draft["rooms"]) == (9, 13, 2)
    assert draft["isRooftopAddition"] is False  # from the floor number, not the blank checkbox


def test_repost_contact_is_the_store_the_page_shows():
    draft = chinatrust_housing.normalize(raw("OH5769726"))
    assert draft["contact"]["name"] == "住商不動產 仁愛光復加盟店"
    assert draft["contact"]["company"] == "好厝多不動產經紀股份有限公司"
    # the description agrees: 「不能養寵物」
    assert draft["cookingAllowed"] is False and draft["petsAllowed"] is False
    without_page = chinatrust_housing.normalize({**raw("OH5769726"), "page": {}})
    assert without_page["contact"]["name"] == "住商不動產 仁愛光復加盟店"


def test_finish_keeps_review_and_passes_price():
    listing = pipeline.finish(chinatrust_housing.normalize(raw("C0374415")), raw("C0374415"),
                              {"review": {"status": "contacted", "notes": "x", "rating": 4}}, client=None)
    assert "jevInputs" not in listing and "photoUrls" not in listing
    assert listing["review"]["status"] == "contacted"
    assert listing["hasKitchen"] is True  # 開伙：接受 fallback
    assert listing["criteria"]["failed"] == []
    assert listing["criteria"]["unknown"] == ["balcony", "separate-bedroom"]  # no photos downloaded


def test_finish_repost_leaves_price_unknown():
    listing = pipeline.finish(chinatrust_housing.normalize(raw("OH5743531")), raw("OH5743531"), None, client=None)
    assert "total-monthly-price" in listing["criteria"]["unknown"]
    assert listing["locationSource"] == "chinatrust-housing-position"


def test_search_arg_follows_criteria():
    arg = chinatrust_housing.search_arg()
    assert arg.startswith("臺北市-city/中山區-松山區-大安區-信義區-內湖區-中正區-大同區-南港區-town/0-40000-price/")
    assert "整層住家-獨立套房-use" in arg and "電梯大樓-華廈-category" in arg


def test_plausible_drops_shared_rooms_and_price():
    item = {"type": "整層住家", "rent": "39000", "addr": "臺北市大安區市民大道三段"}
    assert chinatrust_housing.plausible(item)
    assert not chinatrust_housing.plausible({**item, "type": "雅房"})
    assert not chinatrust_housing.plausible({**item, "rent": "41000"})
    assert not chinatrust_housing.plausible({**item, "addr": "臺北市萬華區西園路"})


def test_fetch_details_records_unavailable(monkeypatch, tmp_path):
    class Response:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"RS": "ERR"}

    calls = []

    class Client:
        def post(self, url, **kwargs):
            calls.append(url)
            return Response()

    snapshot = tmp_path / "latest-list.json"
    snapshot.write_text(json.dumps({"items": {"OH1": {"house_id": "OH1", "rent": "30000"}}}))
    monkeypatch.setattr(chinatrust_housing, "list_snapshot", lambda source: snapshot)
    monkeypatch.setattr(chinatrust_housing, "raw_dir", lambda source: tmp_path)
    monkeypatch.setattr(source_helpers, "DATA", tmp_path)
    monkeypatch.setattr(chinatrust_housing, "client", Client)
    assert chinatrust_housing.fetch_details(10, 72) == 0
    assert list(json.loads((tmp_path / "cache" / "chinatrust-housing-unavailable.json").read_text())) == ["OH1"]
    assert not (tmp_path / "OH1.json").exists()
    chinatrust_housing.fetch_details(10, 72)
    assert len(calls) == 1  # not re-requested on the next run
