import json
from pathlib import Path

import pytest

from rent_open_collector import pipeline
from rent_open_collector.sources import rent_591

FIXTURES = Path(__file__).parent / "fixtures" / "rent-591"


def raw(listing_id: str) -> dict:
    return json.loads((FIXTURES / f"{listing_id}.json").read_text())


@pytest.fixture(autouse=True)
def offline_geocode(monkeypatch):
    monkeypatch.setattr(pipeline.geocode, "locate", lambda address: {
        "lat": 25.05, "lng": 121.55, "matched": address, "precision": "street"})


def test_normalize_regular_flat():
    draft = rent_591.normalize(raw("21558831"))
    assert draft["id"] == "rent-591-21558831"
    assert draft["district"] == "中山區"
    assert draft["floor"] == 8 and draft["totalFloors"] == 8
    assert draft["location"] and draft["locationSource"] == "591-position"
    assert draft["totalMonthlyTwd"] and draft["totalMonthlyTwd"] <= 40000
    assert draft["photoUrls"] and draft["jevInputs"]["layout"]


def test_finish_keeps_review_and_passes():
    listing = pipeline.finish(rent_591.normalize(raw("21558831")), raw("21558831"),
                              {"review": {"status": "contacted", "notes": "x", "rating": 4}}, client=None)
    assert "jevInputs" not in listing and "photoUrls" not in listing
    assert listing["review"]["status"] == "contacted"
    assert listing["criteria"]["failed"] == []


def test_zero_position_is_geocoded_and_approximate():
    listing = pipeline.finish(rent_591.normalize(raw("22288900")), raw("22288900"), None, client=None)
    assert listing["locationSource"] == "nominatim-address"
    assert listing["commute"]["approximate"] is True


def test_commercial_use_and_described_rent_need_review():
    listing = pipeline.finish(rent_591.normalize(raw("22232696")), raw("22232696"), None, client=None)
    assert listing["legalUse"] == "商業用" and listing["nonResidentialUse"] is True
    assert listing["describedRentTwd"] > listing["rentTwd"]
    assert {"residential-use", "price-check"} <= set(listing["criteria"]["unknown"])
    assert len(listing["reviewNotes"]) >= 2


def test_search_params_follow_criteria():
    params = rent_591.search_params()
    assert params["section"] == "1,2,3,4,5,7,10,11"
    assert params["price"] == "0_40000"
