import pytest

from rent_open_collector import common, taiwan_regions
from rent_open_collector.sources import century21, housefun, rent_591, taiwan_realty


def test_table_has_every_city_and_district():
    assert len(taiwan_regions.city_names()) == 22
    assert sum(len(taiwan_regions.districts(c)) for c in taiwan_regions.city_names()) == 368
    assert len(taiwan_regions.districts("臺北市")) == 12
    assert len(taiwan_regions.districts("新北市")) == 29
    assert len(taiwan_regions.districts("高雄市")) == 38


def test_zip_codes_and_spelling():
    assert taiwan_regions.zip_code("臺北市", "大安區") == "106"
    assert taiwan_regions.zip_code("台北市", "大安區") == "106"  # 台 is normalized to 臺
    assert taiwan_regions.zip_code("新北市", "板橋區") == "220"
    assert taiwan_regions.zip_code("臺中市", "大安區") == "439"
    assert taiwan_regions.zip_code("雲林縣", "台西鄉") == "636"
    # 新竹市 shares one postal code across its districts
    assert taiwan_regions.zip_codes("新竹市", ["東區", "北區"]) == ["300"]
    assert taiwan_regions.normalize("東　區") == "東區"


def test_validate_names_the_valid_choices():
    taiwan_regions.validate("新北市", ["板橋區", "中和區"])
    with pytest.raises(ValueError, match="unknown city or county '新東市'; valid names: 臺北市, 新北市"):
        taiwan_regions.validate("新東市", [])
    with pytest.raises(ValueError, match=r"unknown district\(s\) 大安區 in 新北市; valid names: 萬里區"):
        taiwan_regions.validate("新北市", ["板橋區", "大安區"])


def test_split_address():
    assert taiwan_regions.split_address("TW台北市中山區民生東路一段") == ("臺北市", "中山區", "民生東路一段")
    assert taiwan_regions.split_address("220新北市板橋區文化路") == ("新北市", "板橋區", "文化路")
    assert taiwan_regions.split_address("新竹縣竹北市光明六路") == ("新竹縣", "竹北市", "光明六路")
    assert taiwan_regions.split_address("臺南市中西區民族路") == ("臺南市", "中西區", "民族路")
    assert taiwan_regions.split_address("板橋區文化路", default_city="新北市") == ("新北市", "板橋區", "文化路")
    assert taiwan_regions.district_of("新北市板橋區文化路", "臺北市") is None
    assert taiwan_regions.district_of("新北市板橋區文化路", "新北市") == "板橋區"


def test_config_region_is_validated(configure):
    configure(city="台北市", districts=["大安區", "信義區"])
    assert common.city() == "臺北市"
    assert common.search_districts() == ["大安區", "信義區"]
    configure(city="新北市", districts=[])
    assert len(common.search_districts()) == 29  # no districts listed: the whole city
    configure(city="新北市", districts=["大安區"])
    with pytest.raises(SystemExit, match="unknown district"):
        common.search_districts()
    configure(city="Taipei")
    with pytest.raises(SystemExit, match="valid names"):
        common.city()


def test_locale_is_validated(configure):
    configure(locale="fr")
    with pytest.raises(SystemExit, match="locale"):
        common.locale()


@pytest.mark.parametrize("table", [
    {city: entry["sections"] for city, entry in rent_591.REGIONS.items()},
    {city: entry["areas"] for city, entry in housefun.CITIES.items()},
    {city: entry["zips"] for city, entry in century21.CITIES.items()},
    {city: entry["zips"] for city, entry in taiwan_realty.CITIES.items()},
], ids=["rent-591", "housefun", "century21", "taiwan-realty"])
def test_site_tables_cover_every_district(table):
    for city, codes in table.items():
        assert set(codes) == set(taiwan_regions.districts(city)), city


def test_591_section_ids_are_unique_across_cities():
    ids = [section for region in rent_591.REGIONS.values() for section in region["sections"].values()]
    assert len(ids) == len(set(ids))
