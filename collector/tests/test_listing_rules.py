from rent_open_collector import duplicates, listing_rules


def test_parse_floor():
    assert listing_rules.parse_floor("10F/13F") == {"floor": 10, "totalFloors": 13, "isBasement": False, "isRooftopAddition": False}
    assert listing_rules.parse_floor("B1/5F")["isBasement"] is True
    assert listing_rules.parse_floor("頂層加蓋/5F")["isRooftopAddition"] is True


def test_text_rules():
    listing = {"title": "近捷運三房", "description": "本物件禁開伙，月租 32,000 元", "hasKitchen": True,
               "rentTwd": 25000, "floor": 3, "legalUse": "住家用"}
    listing_rules.apply_text_rules(listing)
    assert listing["hasKitchen"] is None
    assert listing["describedRentTwd"] == 32000
    assert listing["isStorefront"] is False and listing["nonResidentialUse"] is False
    assert len(listing["reviewNotes"]) == 2


def test_storefront_rules():
    shop = {"title": "一樓店面出租", "description": "", "floor": 1}
    listing_rules.apply_text_rules(shop)
    assert shop["isStorefront"] is True
    salon = {"title": "一樓住家", "description": "適合美甲工作室", "floor": 1}
    listing_rules.apply_text_rules(salon)
    assert salon["isStorefront"] is None


def test_shared_flat_overrules_source_kind():
    jev = {"answers": {}, "probabilities": {"unit_kind": {"shared_suite": 0.3, "room": 0.25, "whole_unit": 0.45}}}
    assert listing_rules.resolve_unit_kind("whole-unit", jev, "", "") == "shared-suite"
    assert listing_rules.resolve_unit_kind("whole-unit", None, "共生宅", "") is None
    assert listing_rules.resolve_unit_kind("whole-unit", None, "三房", "") == "whole-unit"


def flat(**overrides):
    base = {"source": "a", "listingStatus": "active", "floor": 5, "totalFloors": 12, "rooms": 2, "areaPing": 25.0,
            "rentTwd": 30000, "totalMonthlyTwd": 32000, "location": {"lat": 25.05, "lng": 121.55}}
    return {**base, **overrides}


def test_flat_match():
    assert duplicates.flat_match(flat(), flat(source="b")) == "same"
    assert duplicates.flat_match(flat(), flat(rooms=3)) == "possible"
    assert duplicates.flat_match(flat(), flat(rooms=3, totalFloors=7)) is None
    assert duplicates.flat_match(flat(), flat(floor=6)) is None
    new, other = flat(id="n"), flat(source="b", id="o")
    assert duplicates.cross_source_matches([new], [new, other]) == [(new, other, "same")]


def test_flat_match_uses_any_stated_area():
    agency = flat(source="b", areaPing=34.5, areaBreakdown={"indoorPing": 25.0})
    assert duplicates.flat_match(flat(), agency) == "same"


def test_non_residential_legal_use():
    office = {"title": "", "description": "", "legalUse": "一般事務所"}
    listing_rules.apply_text_rules(office)
    assert office["nonResidentialUse"] is True and "一般事務所" in office["reviewNotes"][0]
    home = {"title": "", "description": "", "legalUse": "集合住宅"}
    listing_rules.apply_text_rules(home)
    assert home["nonResidentialUse"] is False


def test_occupancy_limit_note():
    listing = {"title": "獨立套房 限單身", "description": ""}
    listing_rules.apply_text_rules(listing)
    assert any("限單身" in n for n in listing["reviewNotes"])


def test_duplex_from_text_and_jev():
    jev_no = {"answers": {"duplex": "no"}, "probabilities": {"duplex": {"yes": 0.02}}}
    jev_unsure = {"answers": {"duplex": None}, "probabilities": {"duplex": {"yes": 0.5, "not_stated": 0.5}}}
    assert listing_rules.resolve_duplex({"title": "挑高樓中樓 近捷運"}, jev_no) is True
    assert listing_rules.resolve_duplex({"title": "電梯兩房"}, jev_no) is False
    assert listing_rules.resolve_duplex({"title": "電梯兩房"}, jev_unsure) is None
    assert listing_rules.resolve_duplex({"title": "電梯兩房"}, {"answers": {"duplex": "yes"}}) is True
    assert listing_rules.resolve_duplex({"title": "電梯兩房"}, None) is None  # Jev not asked yet


def test_area_requirement_allows_smaller_duplex():
    from rent_open_collector import criteria

    def area_result(area, duplex):
        result = criteria.evaluate({"areaPing": area, "isDuplex": duplex})
        return "fail" if "area" in result["failed"] else "unknown" if "area" in result["unknown"] else "ok"

    assert area_result(12, False) == "ok"
    assert area_result(11.5, False) == "fail"
    assert area_result(11.5, True) == "ok"
    assert area_result(11.5, None) == "unknown"
    assert area_result(9.9, True) == "fail"
    assert area_result(None, False) == "unknown"
