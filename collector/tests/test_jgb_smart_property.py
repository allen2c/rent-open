import json
from pathlib import Path

import pytest

from rent_open_collector import pipeline
from rent_open_collector.sources import jgb_smart_property as source
from rent_open_collector.sources import source_helpers

FIXTURES = Path(__file__).parent / "fixtures" / "jgb-smart-property"


def raw(listing_id: str) -> dict:
    return json.loads((FIXTURES / f"{listing_id}.json").read_text())


@pytest.fixture(autouse=True)
def offline_geocode(monkeypatch):
    monkeypatch.setattr(pipeline.geocode, "locate", lambda address: {
        "lat": 25.05, "lng": 121.55, "matched": address, "precision": "street"})


def test_normalize_whole_unit_with_management_fee():
    draft = source.normalize(raw("26900"))
    assert draft["id"] == "jgb-smart-property-26900"
    assert draft["url"] == "https://www.jgbsmart.com/house/001DKG"
    assert draft["district"] == "內湖區" and draft["address"] == "臺北市內湖區内湖路一段"
    assert draft["location"] is None  # no coordinates on the site: the pipeline geocodes
    assert draft["rentTwd"] == 23500
    assert (draft["managementFeeTwd"], draft["managementFeeIncluded"], draft["totalMonthlyTwd"]) == (800, False, 24300)
    assert draft["depositMonths"] == 2
    assert draft["unitKind"] == "whole-unit" and draft["buildingType"] == "mid-rise-with-elevator"
    assert draft["hasElevator"] is True
    assert (draft["floor"], draft["totalFloors"]) == (5, 5)
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"], draft["balconies"]) == (1, 1, 1, 1)
    assert draft["hasBalcony"] is True and draft["cookingAllowed"] is True and draft["petsAllowed"] is True
    assert draft["areaPing"] == 9.14 and draft["areaKind"] == "listed-usable"
    assert draft["nearestTransit"] == {"name": "劍南路站", "meters": None}
    assert draft["minimumLease"] == "1 年"
    assert draft["posterKind"] == "management-company"
    assert draft["contact"]["company"] == "豐馥包租"
    assert any(note.startswith("其他月費") for note in draft["reviewNotes"])
    assert draft["jevInputs"] == {"layout": "1房 1廳 1衛", "floor": "5/5樓"}
    assert draft["photoUrls"] and draft["photoUrls"][0].startswith("https://img.jgbsmart.com/")


def test_normalize_suite_with_unstated_fee_and_masked_address():
    draft = source.normalize(raw("36711"))
    assert draft["unitKind"] == "independent-suite"
    # 'TW台北市中山區民生東一段XX號11樓之1': cut at the mask, 路 restored for the geocoder
    assert draft["address"] == "臺北市中山區民生東路一段"
    assert draft["managementFeeTwd"] is None and draft["managementFeeIncluded"] is None
    assert draft["totalMonthlyTwd"] is None
    assert draft["buildingType"] == "elevator-building" and draft["hasElevator"] is True
    assert (draft["floor"], draft["totalFloors"]) == (11, 12)
    assert draft["legalUse"] == "住家用"
    assert draft["hasBalcony"] is True  # a 陽台 equipment space
    assert "含水費" in draft["sourceTags"]
    assert "冷氣" in draft["appliances"] and "雙人床" in draft["furniture"]
    assert len(draft["photoUrls"]) == 10


def test_normalize_basement_suite():
    draft = source.normalize(raw("57602"))
    assert (draft["floor"], draft["totalFloors"]) == (-1, 7)
    assert draft["isBasement"] is True and draft["jevInputs"]["floor"] == "B1/7樓"
    assert draft["cookingAllowed"] is False and draft["petsAllowed"] is False
    assert draft["address"] == "臺北市中山區北安路458巷39號"
    assert draft["buildingAgeYears"] == 42
    assert draft["hasBalcony"] is None  # no 陽台 space listed: unknown, not no
    # 大樓 but no 電梯 ticked in the common facilities: unknown, not inferred from the type
    assert draft["buildingType"] == "elevator-building" and draft["hasElevator"] is None
    assert any(note.startswith("電梯") for note in draft["reviewNotes"])


def test_elevator_only_from_the_ticked_lift():
    base = raw("57602")
    props = base["detail"]["props"]

    def elevator(building_type, total="4"):
        changed = {**props, "building-type": f'"{building_type}"', "floors": f'{{ current: "2", total: "{total}" }}'}
        return source.normalize({**base, "detail": {**base["detail"], "props": changed}})["hasElevator"]

    assert elevator("公寓") is False  # walk-up
    assert elevator("透天") is False
    assert elevator("公寓", total="7") is None
    assert elevator("華廈") is None


def test_tax_and_registration_only_when_the_description_says_so():
    base = raw("57602")
    props = base["detail"]["props"]

    def draft(text):
        restrictions = json.dumps({**source.parse_js(props["restrictions"]), "sourceAdditional": text}, ensure_ascii=False)
        return source.normalize({**base, "detail": {**base["detail"], "props": {**props, "restrictions": restrictions}}})

    assert (draft("可報稅、可設籍")["taxDeductible"], draft("可報稅、可設籍")["householdRegistrationAllowed"]) == (True, True)
    assert (draft("不可報稅，不能入籍")["taxDeductible"], draft("不可報稅，不能入籍")["householdRegistrationAllowed"]) == (False, False)
    assert (draft("近捷運")["taxDeductible"], draft("近捷運")["householdRegistrationAllowed"]) == (None, None)


def test_finish_geocodes_and_evaluates():
    listing = pipeline.finish(source.normalize(raw("26900")), raw("26900"),
                              {"review": {"status": "contacted", "notes": "x", "rating": 4}}, client=None)
    assert "jevInputs" not in listing and "photoUrls" not in listing
    assert listing["review"]["status"] == "contacted"
    assert listing["locationSource"] == "nominatim-address" and listing["location"] == {"lat": 25.05, "lng": 121.55}
    assert listing["hasKitchen"] is True  # from 可開伙
    assert {"elevator", "balcony", "kitchen", "unit-kind", "total-monthly-price"}.isdisjoint(
        listing["criteria"]["failed"] + listing["criteria"]["unknown"])


def test_finish_suite_with_unknown_fee_and_basement():
    listing = pipeline.finish(source.normalize(raw("36711")), raw("36711"), None, client=None)
    assert "total-monthly-price" in listing["criteria"]["unknown"]
    basement = pipeline.finish(source.normalize(raw("57602")), raw("57602"), None, client=None)
    assert "not-basement" in basement["criteria"]["failed"]


def test_plausible_filter():
    item = {"premises_use_for": "residential", "address": "台北市大安區通化街200巷", "spec": "套房",
            "name": "通化美公寓", "rent": "25,000"}
    districts = {"大安區"}
    assert source.plausible(item, districts, 40000)
    assert source.plausible({**item, "spec": "2房1廳1衛"}, districts, 40000)
    assert not source.plausible({**item, "spec": "雅房"}, districts, 40000)
    assert not source.plausible({**item, "spec": "4個座位"}, districts, 40000)
    assert not source.plausible({**item, "name": "半伴共居公寓_大安_VR", "spec": "5房2廳2衛"}, districts, 40000)
    assert not source.plausible({**item, "address": "台北市萬華區西園路二段X號"}, districts, 40000)
    assert not source.plausible({**item, "rent": "100"}, districts, 40000)  # test data
    assert not source.plausible({**item, "rent": "41,000"}, districts, 40000)


def test_parse_js_object_literal():
    assert source.parse_js('{ current: "11", total: "12", }') == {"current": "11", "total": "12"}
    assert source.parse_js('{ a: "x: y, z", b: [{"c": 1}], }') == {"a": "x: y, z", "b": [{"c": 1}]}
    assert source.parse_js("'大樓與群組'") == "大樓與群組"
    assert source.parse_js("null") is None and source.parse_js("") is None


def test_unavailable_detail_is_remembered_and_skipped(tmp_path, monkeypatch):
    item = raw("26900")["listItem"]
    monkeypatch.setattr(source_helpers, "DATA", tmp_path)
    monkeypatch.setattr(source, "raw_dir", lambda _: tmp_path / "raw")
    monkeypatch.setattr(source, "list_snapshot", lambda _: tmp_path / "raw" / "latest-list.json")
    source.write_json(tmp_path / "raw" / "latest-list.json", {"items": {"26900": item}})
    requested = []

    class RedirectedHome:
        def get(self, url):
            requested.append(url)
            # removed listings redirect to the home page, which has no listing props
            return type("Response", (), {"status_code": 200, "text": "<html>home</html>"})()

    monkeypatch.setattr(source, "client", lambda: RedirectedHome())
    source.fetch_details(10, 72)
    assert len(requested) == 1 and "26900" in source.read_json(tmp_path / "cache" / "jgb-smart-property-unavailable.json")
    assert sorted(p.name for p in (tmp_path / "raw").iterdir()) == ["latest-list.json"]
    source.fetch_details(10, 72)
    assert len(requested) == 1  # skipped while the list entry is unchanged
    source.write_json(tmp_path / "raw" / "latest-list.json", {"items": {"26900": {**item, "rent": "22,000"}}})
    source.fetch_details(10, 72)
    assert len(requested) == 2  # a changed list entry is tried again


def test_test_data_is_dropped_and_left_out_of_the_list(tmp_path, monkeypatch):
    fixture = raw("26900")
    item = fixture["listItem"]
    monkeypatch.setattr(source_helpers, "DATA", tmp_path)
    monkeypatch.setattr(source, "raw_dir", lambda _: tmp_path / "raw")
    monkeypatch.setattr(source, "list_snapshot", lambda _: tmp_path / "raw" / "latest-list.json")
    source.write_json(tmp_path / "raw" / "latest-list.json", {"items": {"26900": item}})
    page = '<x :compony-name="&quot;test_company&quot;"></x><estate-basic-info :rent="{amount: 23500}"></estate-basic-info>'

    class TestAccount:
        def get(self, url, params=None):
            if params:  # the search API
                return type("Response", (), {"raise_for_status": lambda self: None, "json": lambda self: {
                    "data": {"list": [item], "pageNav": {"last_page": 1}}}})()
            return type("Response", (), {"status_code": 200, "text": page})()

    monkeypatch.setattr(source, "client", lambda: TestAccount())
    source.fetch_details(10, 72)
    assert source.read_json(tmp_path / "cache" / "jgb-smart-property-unavailable.json")["26900"]["reason"] == "test-data"
    assert source.read_json(tmp_path / "raw" / "latest-list.json")["items"] == {}  # build marks old copies removed
    assert sorted(p.name for p in (tmp_path / "raw").iterdir()) == ["latest-list.json"]
    # the next list fetch leaves it out while its list entry is unchanged
    monkeypatch.setattr(source, "search_districts", lambda: ["內湖區"])
    assert "26900" not in source.fetch_list()
    (tmp_path / "cache" / "jgb-smart-property-unavailable.json").unlink()
    assert "26900" in source.fetch_list()  # and only because of the cache
