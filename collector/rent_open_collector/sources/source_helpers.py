"""Helpers shared by source modules: HTML to text, city tables, and the unavailable-listing memory."""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import date, timedelta
from pathlib import Path

from .. import taiwan_regions
from ..common import DATA, read_json, write_json

ALL_CITIES = frozenset(taiwan_regions.city_names())


def load_site_table(module_file: str, name: str) -> dict[str, dict]:
    """sources/<name>.json "cities": a site's own codes per city (臺 spelling)."""
    return json.loads((Path(module_file).with_name(name)).read_text())["cities"]


def site_city_name(city: str) -> str:
    """'臺北市' -> '台北市': most sites write 台 in city names."""
    return city.replace("臺", "台")


def district_in(address: str | None, city: str) -> str | None:
    """The district of `city` an address is in: its prefix ('台北市中山區…', '中山區…'), else the first
    district name of `city` found in the text. None when the address names another city."""
    found_city, district, _ = taiwan_regions.split_address(address, default_city=city)
    if found_city and found_city != taiwan_regions.normalize(city):
        return None
    if district:
        return district
    text = taiwan_regions.normalize(address or "")
    return next((name for name in taiwan_regions.districts(city) if name in text), None)


def html_text(fragment: str | None, keep_lines: bool = True) -> str:
    """HTML fragment -> plain text. <br> becomes a line break (kept when keep_lines), other whitespace collapses."""
    plain = re.sub(r"<!--.*?-->", "", fragment or "", flags=re.S)
    plain = re.sub(r"<br\s*/?>", "\n", plain)
    plain = html.unescape(re.sub(r"<[^>]+>", " ", plain)).replace("\xa0", " ")
    if not keep_lines:
        return re.sub(r"\s+", " ", plain).strip()
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\s*\n\s*", "\n", plain)).strip()


def entry_hash(item: dict) -> str:
    return hashlib.sha256(json.dumps(item, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


class UnavailableListings:
    """Listings whose detail page is gone (404, taken down, test data).

    They are skipped until their list entry changes or RETRY_DAYS pass, so a
    removed listing is not re-requested every run. Stored in
    data/cache/<source>-unavailable.json, never under raw_dir (the pipeline
    reads every JSON there as a listing).
    """

    RETRY_DAYS = 7

    def __init__(self, source: str):
        self.path = DATA / "cache" / f"{source}-unavailable.json"
        self.marks: dict[str, dict] = read_json(self.path) or {}

    def __contains__(self, listing_id: str) -> bool:
        return listing_id in self.marks

    def skip(self, listing_id: str, item: dict, today: date | None = None) -> bool:
        mark = self.marks.get(listing_id)
        if not mark or mark.get("listEntry") != entry_hash(item):
            return False
        return date.fromisoformat(mark["date"]) > (today or date.today()) - timedelta(days=self.RETRY_DAYS)

    def mark(self, listing_id: str, item: dict, reason: str = "unavailable") -> None:
        self.marks[listing_id] = {"date": date.today().isoformat(), "listEntry": entry_hash(item), "reason": reason}
        write_json(self.path, self.marks)

    def clear(self, listing_id: str) -> None:
        if self.marks.pop(listing_id, None) is not None:
            write_json(self.path, self.marks)
