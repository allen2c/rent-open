"""Listing sources. Each module provides:

  SOURCE        id used in listing ids and data paths, e.g. "rent-591"
  NAME          display name, e.g. "591 租屋網"
  SUPPORTED_CITIES      cities and counties (臺 spelling) the module can search
  LIVE_VERIFIED_CITIES  the subset checked against the live site
  PHOTO_HEADERS extra headers for photo downloads (optional)
  fetch_list() -> dict[str, dict]
      fetch every search result, write raw_dir/latest-list.json, return items by id
  fetch_details(max_details, refresh_hours) -> int
      fetch new or stale detail pages into raw_dir/<id>.json; return how many are still pending
  normalize(raw) -> dict
      raw page -> draft listing (see pipeline.py)

Add a new source to ALL_SOURCES. `SOURCES` is the configured selection: the
sources that support config.json region.city and are listed in
sources.enabled ("all" or a list of ids). The daily run goes through them in order.
"""

from __future__ import annotations

from functools import cache
from types import ModuleType

from .. import common
from ..common import config_path, log
from . import (century21, chinatrust_housing, hbhousing, housefun, jgb_smart_property, rent_591, sinyi,
               taipei_rental_management, taiwan_realty, zuyou_rental_platform)

ALL_SOURCES: list[ModuleType] = [rent_591, sinyi, housefun, hbhousing, chinatrust_housing, taipei_rental_management,
                                 century21, taiwan_realty, zuyou_rental_platform, jgb_smart_property]
BY_ID = {source.SOURCE: source for source in ALL_SOURCES}


def supports(source: ModuleType, city_name: str) -> bool:
    return city_name in source.SUPPORTED_CITIES


def skip_reason(source: ModuleType, city_name: str, enabled: str | list[str]) -> str | None:
    """Why `source` is left out of a run, or None when it runs."""
    if enabled != "all" and source.SOURCE not in enabled:
        return "not listed in sources.enabled"
    if not supports(source, city_name):
        return f"does not cover {city_name}"
    return None


def select(city_name: str, enabled: str | list[str]) -> tuple[list[ModuleType], dict[str, str]]:
    """(sources to run, {skipped source id: reason}) for a city and a sources.enabled setting."""
    if enabled != "all":
        if not isinstance(enabled, list):
            raise SystemExit(f'{config_path()}: sources.enabled must be "all" or a list of source ids')
        unknown = [name for name in enabled if name not in BY_ID]
        if unknown:
            raise SystemExit(f"{config_path()}: unknown source id(s) {', '.join(unknown)} in sources.enabled; "
                             f"valid ids: {', '.join(BY_ID)}")
    chosen, skipped = [], {}
    for source in ALL_SOURCES:
        reason = skip_reason(source, city_name, enabled)
        if reason:
            skipped[source.SOURCE] = reason
        else:
            chosen.append(source)
    return chosen, skipped


def enabled_setting() -> str | list[str]:
    """config.json sources.enabled; "all" when missing."""
    return (common.config().get("sources") or {}).get("enabled", "all")


@cache
def configured_sources() -> tuple[ModuleType, ...]:
    """The sources for config.json; each skipped source is logged once."""
    chosen, skipped = select(common.city(), enabled_setting())
    for source_id, reason in skipped.items():
        log(f"{source_id}: skipped, {reason}")
    return tuple(chosen)


def __getattr__(name: str):
    # `from .sources import SOURCES` reads config.json only when it is first used
    if name == "SOURCES":
        return list(configured_sources())
    raise AttributeError(name)
