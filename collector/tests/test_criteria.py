"""criteria.evaluate with explicit settings and people, and the occupancy rule."""

from rent_open_collector import criteria, listing_rules
from rent_open_collector.messages import note

FLAT = {
    "commute": {"a": 30, "b": 40, "c": 20}, "unitKind": "whole-unit", "hasElevator": True, "hasBalcony": True,
    "hasKitchen": True, "areaPing": 15, "isDuplex": False, "bedPlacement": "separate-room", "hasWindowAc": False,
    "totalMonthlyTwd": 30000, "isRooftopAddition": False, "isBasement": False, "isSheetMetalStructure": False,
    "isIllegalPartition": False, "isStorefront": False, "occupancyLimit": None, "nonResidentialUse": False,
    "describedRentTwd": None, "locationPrecision": "exact",
}
STRICT = {
    "maxCommuteMinutesEachPerson": 45, "acceptedUnitKinds": ["whole-unit"], "requireElevator": True,
    "requireBalcony": True, "requireKitchen": True, "requireSeparateBedroom": True,
    "rejectWindowAirConditioner": True, "maxMonthlyTotalTwd": 35000, "minAreaPing": 12,
    "excludeBuildingTypes": ["rooftop-addition", "basement"], "occupants": {"count": 2, "genders": []},
}


def test_everything_off_passes_a_bare_listing():
    assert criteria.evaluate({}, settings={}, people=["a"]) == {"passes": True, "failed": [], "unknown": []}


def test_criteria_toggled_off_are_not_checked():
    unknown_everything = {"commute": {}}
    strict = criteria.evaluate(unknown_everything, settings=STRICT, people=["a"])
    assert {"commute-a", "unit-kind", "elevator", "balcony", "kitchen", "area", "separate-bedroom",
            "total-monthly-price", "not-rooftop-addition", "not-basement"} == set(strict["unknown"])
    relaxed = {**STRICT, "requireElevator": False, "requireBalcony": None, "maxCommuteMinutesEachPerson": None,
               "minAreaPing": None, "excludeBuildingTypes": [], "acceptedUnitKinds": []}
    assert set(criteria.evaluate(unknown_everything, settings=relaxed, people=["a"])["unknown"]) == {
        "kitchen", "separate-bedroom", "total-monthly-price"}


def test_commute_is_checked_for_every_person():
    one = criteria.evaluate(FLAT, settings=STRICT, people=["a"])
    assert one["passes"]
    three = criteria.evaluate(FLAT, settings={**STRICT, "maxCommuteMinutesEachPerson": 30}, people=["a", "b", "c"])
    assert three["failed"] == ["commute-b"]
    # just over the limit is reviewed, not failed
    near = criteria.evaluate(FLAT, settings={**STRICT, "maxCommuteMinutesEachPerson": 38}, people=["a", "b", "c"])
    assert near["failed"] == [] and near["unknown"] == ["commute-b"]
    missing = criteria.evaluate({**FLAT, "commute": {"a": 30}}, settings=STRICT, people=["a", "b", "c"])
    assert missing["unknown"] == ["commute-b", "commute-c"]


def test_occupants_fit():
    single = {"maxPeople": 1, "gender": None}
    women = {"maxPeople": None, "gender": "female"}
    assert criteria.occupants_fit(single, {"count": 1, "genders": ["male"]})
    assert not criteria.occupants_fit(single, {"count": 2, "genders": []})
    assert not criteria.occupants_fit(single, {"count": 3, "genders": ["female"]})
    assert criteria.occupants_fit(women, {"count": 3, "genders": ["female"]})
    assert not criteria.occupants_fit(women, {"count": 2, "genders": ["female", "male"]})
    assert criteria.occupants_fit(women, {"count": 1, "genders": []})  # gender not configured: not judged
    assert criteria.occupants_fit(single, None)


def test_occupancy_limit_asks_only_when_the_occupants_do_not_fit():
    listing = {"title": "精緻套房 限單身", "description": ""}
    listing_rules.apply_text_rules(listing)
    flat = {**FLAT, "occupancyLimit": listing["occupancyLimit"]}
    alone = criteria.evaluate(flat, settings={**STRICT, "occupants": {"count": 1, "genders": []}}, people=["a"])
    assert alone["passes"]
    three = criteria.evaluate(flat, settings={**STRICT, "occupants": {"count": 3, "genders": []}}, people=["a", "b", "c"])
    assert three["unknown"] == ["occupancy"]


def test_notes_follow_the_configured_locale(configure):
    configure(locale="en")
    listing = {"title": "套房 限女", "description": "禁開伙", "hasKitchen": True}
    listing_rules.apply_text_rules(listing)
    assert listing["reviewNotes"] == ["Kitchen: the description says 「禁開伙」 but the listing ticks cooking allowed",
                                      "Occupancy limit: the listing says 「限女」"]
    configure(locale="zh-TW")
    assert note("occupancy-limit", words="限女") == "入住限制：刊登寫「限女」"
