"""Every test runs against a throwaway instance: a config.json and a synthetic commute grid.

RENT_OPEN_INSTANCE_DIR is set before rent_open_collector is imported, so no test
reads or writes a real instance. The `configure` fixture swaps in other settings.
"""

from __future__ import annotations

import atexit
import copy
import json
import math
import os
import shutil
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
INSTANCE = Path(tempfile.mkdtemp(prefix="rent-open-test-instance-"))
atexit.register(shutil.rmtree, INSTANCE, ignore_errors=True)
os.environ["RENT_OPEN_INSTANCE_DIR"] = str(INSTANCE)

CONFIG = json.loads((REPO / "config.example.json").read_text())
CONFIG["locale"] = "zh-TW"  # fixtures and assertions quote the Chinese notes
CONFIG["region"]["city"] = "臺北市"
CONFIG["region"]["districts"] = ["中山區", "松山區", "大安區", "信義區", "內湖區", "中正區", "大同區", "南港區"]
CONFIG["sources"] = {"enabled": "all"}
CONFIG["criteria"]["requireBalcony"] = True  # several fixtures are checked for the balcony rule
PERSON_IDS = [person["id"] for person in CONFIG["people"]]


def commute_grid(minutes: int = 30) -> dict:
    """A 2 km grid over greater Taipei where every person needs `minutes` from every point."""
    bounds = {"south": 24.9, "north": 25.2, "west": 121.35, "east": 121.75}
    step = 2000
    rows = math.ceil((bounds["north"] - bounds["south"]) * 111320 / step) + 1
    columns = math.ceil((bounds["east"] - bounds["west"]) * 111320 * math.cos(math.radians(25)) / step) + 1
    points = [{"row": r, "column": c, "minutes": {p: minutes for p in PERSON_IDS}}
              for r in range(rows) for c in range(columns)]
    return {"config": {"bounds": bounds, "stepMeters": step}, "points": points}


(INSTANCE / "data").mkdir(parents=True, exist_ok=True)
(INSTANCE / "config.json").write_text(json.dumps(CONFIG, ensure_ascii=False, indent=2))
(INSTANCE / "data" / "commute-grid.json").write_text(json.dumps(commute_grid()))


@pytest.fixture
def configure(monkeypatch):
    """configure(city=..., districts=..., locale=..., enabled=..., criteria={...}) for one test."""
    from rent_open_collector import common, sources

    def apply(city: str | None = None, districts: list[str] | None = None, locale: str | None = None,
              enabled=None, criteria: dict | None = None) -> dict:
        settings = copy.deepcopy(CONFIG)
        if city is not None:
            settings["region"]["city"] = city
        if districts is not None:
            settings["region"]["districts"] = districts
        if locale is not None:
            settings["locale"] = locale
        if enabled is not None:
            settings["sources"] = {"enabled": enabled}
        if criteria:
            settings["criteria"].update(criteria)
        monkeypatch.setattr(common, "config", lambda: settings)
        common.region.cache_clear()
        sources.configured_sources.cache_clear()
        return settings

    yield apply
    common.region.cache_clear()
    sources.configured_sources.cache_clear()
