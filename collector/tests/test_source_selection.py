"""Which sources run, and the search each one builds for the configured city (no network)."""

import pytest

from rent_open_collector import sources
from rent_open_collector.sources import (century21, chinatrust_housing, hbhousing, housefun, jgb_smart_property,
                                         rent_591, sinyi, taiwan_realty, zuyou_rental_platform)


def ids(modules):
    return [m.SOURCE for m in modules]


def test_every_source_declares_its_cities():
    for source in sources.ALL_SOURCES:
        assert source.SUPPORTED_CITIES, source.SOURCE
        assert source.LIVE_VERIFIED_CITIES <= source.SUPPORTED_CITIES, source.SOURCE


def test_sources_are_filtered_by_city():
    taipei, _ = sources.select("臺北市", "all")
    assert ids(taipei) == ids(sources.ALL_SOURCES)
    new_taipei, skipped = sources.select("新北市", "all")
    assert "taipei-rental-management" not in ids(new_taipei)
    assert skipped == {"taipei-rental-management": "does not cover 新北市"}
    lienchiang, skipped = sources.select("連江縣", "all")
    assert {"sinyi", "taipei-rental-management"} == set(skipped)
    assert "rent-591" in ids(lienchiang)


def test_sources_are_filtered_by_enabled_list():
    chosen, skipped = sources.select("新北市", ["rent-591", "taipei-rental-management"])
    assert ids(chosen) == ["rent-591"]
    assert skipped["taipei-rental-management"] == "does not cover 新北市"
    assert skipped["sinyi"] == "not listed in sources.enabled"
    with pytest.raises(SystemExit, match="unknown source id.*valid ids: rent-591"):
        sources.select("臺北市", ["rent-591", "no-such-site"])


def test_configured_sources_follow_config(configure, capsys):
    configure(city="新北市", districts=["板橋區"], enabled=["rent-591", "taipei-rental-management"])
    assert ids(sources.SOURCES) == ["rent-591"]
    assert ids(sources.SOURCES) == ["rent-591"]
    log = capsys.readouterr().out
    assert log.count("taipei-rental-management: skipped") == 1  # logged once


@pytest.fixture
def new_taipei(configure):
    configure(city="新北市", districts=["板橋區", "中和區"], criteria={"maxMonthlyTotalTwd": 30000})


def test_591_params(new_taipei):
    assert rent_591.search_params() == {"regionid": "3", "section": "26,38", "kind": "1", "price": "0_30000",
                                        "other": "lift"}


def test_591_params_taipei(configure):
    configure(districts=["大安區", "中正區"])
    assert rent_591.search_params()["regionid"] == "1"
    assert rent_591.search_params()["section"] == "1,5"


def test_sinyi_path(new_taipei):
    assert sinyi.search_path("house") == "list/NewTaipei-city/220-235-zip/house-use/t2-type/0-30000-price/"


def test_housefun_conditions(new_taipei):
    conditions = housefun.search_conditions("板橋區", "1", 1)
    assert (conditions["CityId"], conditions["CityName"], conditions["AreaId"], conditions["AreaName"]) == (
        "0001", "新北市", "15", "板橋區")
    assert conditions["PriceH"] == "30000"


def test_housefun_conditions_use_site_spelling(configure):
    configure(city="臺中市", districts=["東區"])
    conditions = housefun.search_conditions("東區", "1", 1)
    assert (conditions["CityName"], conditions["AreaName"]) == ("台中市", "東　區")


def test_hbhousing_path(new_taipei):
    assert hbhousing.list_path() == "/renthouse/新北市/220-235/elevator-mansion-style/3-down-price/apartment-cottage-type"
    assert hbhousing.item_district({"district": "板橋區"}) == "板橋區"


def test_chinatrust_arg_and_filter(new_taipei):
    assert chinatrust_housing.search_arg().startswith("新北市-city/板橋區-中和區-town/0-30000-price/")
    item = {"type": "整層住家", "rent": "25000"}
    assert chinatrust_housing.plausible({**item, "addr": "新北市板橋區文化路"})
    assert not chinatrust_housing.plausible({**item, "addr": "新北市三重區重新路"})
    assert not chinatrust_housing.plausible({**item, "addr": "臺北市中山區民生東路"})


def test_century21_url(new_taipei):
    assert century21.search_url() == ("https://www.century21.com.tw/rent/new-taipei-city/220_235/hugh-rise_mid-rise"
                                      "?priceFilter=0-30000")


def test_century21_hsinchu_city_codes(configure):
    configure(city="新竹市", districts=["東區", "北區"])
    assert "/rent/xinzhu-city/990_992/" in century21.search_url()


def test_taiwan_realty_path(new_taipei):
    assert taiwan_realty.list_path() == "/rent/list/newTaipei-city/220-235-zips/residential-usages/30000down-price"


def test_jgb_params_and_district(new_taipei):
    assert ("city", "新北市") in jgb_smart_property.search_params(30000, 1)
    assert jgb_smart_property.district_of("TW新北市板橋區文化路一段XX號") == "板橋區"
    assert jgb_smart_property.district_of("TW台北市中山區民生東路") is None
    assert jgb_smart_property.street_address("TW台北市中山區民生東一段XX號") == "臺北市中山區民生東路一段"


def test_zuyou_filters_the_configured_city(new_taipei):
    districts = {"板橋區"}
    assert zuyou_rental_platform.plausible({"address": "新北市板橋區文化路1號", "rentMin": 20000}, districts, 30000)
    assert not zuyou_rental_platform.plausible({"address": "台北市板橋區", "rentMin": 20000}, districts, 30000)
    assert not zuyou_rental_platform.plausible({"address": "台北市中山區南京東路", "rentMin": 20000}, {"中山區"}, 30000)
