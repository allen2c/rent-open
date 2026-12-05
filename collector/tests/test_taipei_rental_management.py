import json
from pathlib import Path

import pytest

from rent_open_collector import pipeline
from rent_open_collector.sources import taipei_rental_management as source
from rent_open_collector.sources import source_helpers

FIXTURES = Path(__file__).parent / "fixtures" / "taipei-rental-management"


def raw(listing_id: str) -> dict:
    return json.loads((FIXTURES / f"{listing_id}.json").read_text())


@pytest.fixture(autouse=True)
def offline_geocode(monkeypatch):
    monkeypatch.setattr(pipeline.geocode, "locate", lambda address: {
        "lat": 25.05, "lng": 121.55, "matched": address, "precision": "street"})


def test_normalize_elevator_flat():
    draft = source.normalize(raw("309"))
    assert draft["id"] == "taipei-rental-management-309"
    assert draft["url"] == "https://leasing-and-management.udd.gov.taipei/house/309"
    assert draft["district"] == "內湖區" and draft["address"].startswith("臺北市內湖區")
    assert draft["location"] and draft["locationSource"] == "taipei-rental-management-position"
    assert draft["locationPrecision"] == "exact"
    assert draft["rentTwd"] == 39000
    # no management fee on the site: unknown, not zero
    assert draft["managementFeeTwd"] is None and draft["managementFeeIncluded"] is None
    assert draft["totalMonthlyTwd"] is None
    assert draft["unitKind"] == "whole-unit" and draft["buildingType"] == "elevator-building"
    assert draft["hasElevator"] is True
    assert (draft["floor"], draft["totalFloors"]) == (6, 7)
    assert (draft["rooms"], draft["livingRooms"], draft["bathrooms"]) == (2, 2, 1)
    assert draft["areaPing"] == 39.87 and draft["areaKind"] == "registered"
    assert draft["hasBalcony"] is True and draft["cookingAllowed"] is True
    assert draft["buildingAgeYears"] == 32.8
    assert draft["posterKind"] == "management-company"
    assert draft["contact"]["company"] and draft["contact"]["phone"]
    assert draft["listingStatus"] == "active"
    assert draft["jevInputs"] == {"layout": "2房(室) 2廳 1衛", "floor": "6/7樓"}
    assert draft["photoUrls"][0].startswith("https://leasing-and-management.udd.gov.taipei/housephotos/")


def test_normalize_suite_with_disabled_checklist():
    draft = source.normalize(raw("302"))
    assert draft["unitKind"] == "independent-suite"
    # 陽台 and 可開伙 are shown greyed out: explicit no
    assert draft["hasBalcony"] is False and draft["cookingAllowed"] is False
    assert draft["furniture"] == ["沙發", "床墊", "衣櫃"]
    assert "冰箱" in draft["appliances"] and draft["parking"] == "無車位"


def test_normalize_walk_up_with_full_width_address_and_shared_pin():
    draft = source.normalize(raw("365"))
    assert draft["buildingType"] == "walk-up-apartment" and draft["hasElevator"] is False
    # full-width digits become half-width so the geocoder can read them
    assert draft["address"] == "臺北市大安區和平東路二段118巷0號"
    # the API pin is shared with other addresses: dropped, the pipeline geocodes the address
    assert draft["location"] is None and draft["locationSource"] is None and draft["locationPrecision"] is None
    assert (draft["floor"], draft["totalFloors"]) == (3, 5)


def test_finish_geocodes_listing_with_shared_pin():
    listing = pipeline.finish(source.normalize(raw("365")), raw("365"), None, client=None)
    assert listing["locationSource"] == "nominatim-address" and listing["location"] == {"lat": 25.05, "lng": 121.55}


def test_shared_positions_ignore_same_address():
    every = [
        {"id": 1, "districtName": "大安區", "address": "和平東路二段1號", "lat": 25.0475, "lng": 121.5444},
        {"id": 2, "districtName": "中山區", "address": "龍江路3號", "lat": 25.0475, "lng": 121.5444},
        {"id": 3, "districtName": "內湖區", "address": "內湖路5號", "lat": 25.08, "lng": 121.55},
        {"id": 4, "districtName": "內湖區", "address": "臺北市內湖區內湖路5號", "lat": 25.08, "lng": 121.55},
    ]
    assert source.shared_positions(every) == {"1": ["2"], "2": ["1"]}


def test_address_prefix_is_not_repeated():
    item = {"districtName": "士林區", "address": "臺北市士林區社中街258號"}
    assert source.street_address(item) == "社中街258號"
    assert source.street_address({"districtName": "士林區", "address": "台北市社中街258號"}) == "社中街258號"
    assert source.street_address({"districtName": "士林區", "address": "社中街258號"}) == "社中街258號"


def test_posted_at_has_taipei_offset():
    assert source.posted_at("2026-08-27T09:41:02.8541482") == "2026-08-27T09:41:02+08:00"
    assert source.posted_at("2026-08-27T09:41:02") == "2026-08-27T09:41:02+08:00"
    assert source.posted_at(None) is None
    assert source.normalize(raw("309"))["postedAt"] == "2026-08-27T09:41:02+08:00"


def test_unavailable_detail_is_remembered_and_skipped(tmp_path, monkeypatch):
    item = raw("309")["listItem"]
    monkeypatch.setattr(source_helpers, "DATA", tmp_path)
    monkeypatch.setattr(source, "raw_dir", lambda _: tmp_path / "raw")
    monkeypatch.setattr(source, "list_snapshot", lambda _: tmp_path / "raw" / "latest-list.json")
    source.write_json(tmp_path / "raw" / "latest-list.json", {"items": {"309": item}, "sharedPositions": {}})
    requested = []

    class NotFound:
        def get(self, url):
            requested.append(url)
            return type("Response", (), {"status_code": 404})()

    monkeypatch.setattr(source, "client", lambda: NotFound())
    source.fetch_details(10, 72)
    assert len(requested) == 1 and "309" in source.read_json(tmp_path / "cache" / "taipei-rental-management-unavailable.json")
    assert sorted(p.name for p in (tmp_path / "raw").iterdir()) == ["latest-list.json"]
    source.fetch_details(10, 72)
    assert len(requested) == 1  # skipped while the list entry is unchanged
    source.write_json(tmp_path / "raw" / "latest-list.json", {"items": {"309": {**item, "rent": 38000}}})
    source.fetch_details(10, 72)
    assert len(requested) == 2  # a changed list entry is tried again


def test_rent_over_budget_is_a_known_total():
    assert source.total_monthly(45000) == 45000
    assert source.total_monthly(39000) is None


def test_finish_keeps_review_and_flags_unknown_fee():
    listing = pipeline.finish(source.normalize(raw("309")), raw("309"),
                              {"review": {"status": "contacted", "notes": "x", "rating": 4}}, client=None)
    assert "jevInputs" not in listing and "photoUrls" not in listing
    assert listing["review"]["status"] == "contacted"
    assert listing["hasKitchen"] is True  # from 可開伙
    assert listing["locationSource"] == "taipei-rental-management-position"
    assert "total-monthly-price" in listing["criteria"]["unknown"]
    assert any(note.startswith("管理費") for note in listing["reviewNotes"])
    assert {"elevator", "balcony", "kitchen", "unit-kind"}.isdisjoint(listing["criteria"]["failed"])


def test_finish_suite_fails_balcony():
    listing = pipeline.finish(source.normalize(raw("302")), raw("302"), None, client=None)
    assert "balcony" in listing["criteria"]["failed"]


def test_plausible_filter():
    item = {"houseStatus": 0, "districtName": "大安區", "houseStyle": "二房型", "rent": 30000}
    districts = {"大安區"}
    assert source.plausible(item, districts, 40000)
    assert not source.plausible({**item, "houseStatus": 3}, districts, 40000)
    assert not source.plausible({**item, "districtName": "北投區"}, districts, 40000)
    assert not source.plausible({**item, "rent": 41000}, districts, 40000)
