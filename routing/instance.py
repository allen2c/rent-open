"""Settings and paths shared by the routing scripts.

An instance dir (RENT_OPEN_INSTANCE_DIR, default: the repo root) holds
config.json and data/. Grid bounds come from config.json map.commuteGrid.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
INSTANCE_DIR = Path(os.environ.get("RENT_OPEN_INSTANCE_DIR") or REPO_DIR).expanduser().resolve()
DATA = INSTANCE_DIR / "data"
RAW = DATA / "raw"
CACHE = DATA / "cache"


def _config_path() -> Path:
    own = INSTANCE_DIR / "config.json"
    return own if own.exists() else REPO_DIR / "config.example.json"


CONFIG = json.loads(_config_path().read_text())
BOUNDS: dict[str, float] = CONFIG["map"]["commuteGrid"]["bounds"]
TIMEZONE: str = CONFIG["region"]["timezone"]
OVERLAYS: dict = CONFIG["map"].get("overlays") or {}


def destinations() -> list[dict]:
    """[{"id": person id, "lat", "lng"}] for every person's destination."""
    result = []
    for person in CONFIG["people"]:
        location = person["destination"].get("location")
        if not location:
            raise SystemExit(f'people "{person["id"]}": destination.location missing')
        result.append({"id": person["id"], **location})
    return result


def anchors() -> list[dict]:
    """Extra map markers (config.json places) that get exact minutes."""
    return [{"id": p["id"], **p["location"]} for p in CONFIG.get("places", []) if p.get("location")]


def area_slug() -> str:
    """Cache-file tag for the current bounds, so a different area never reuses a clip."""
    b = BOUNDS
    return f"{b['south']:.3f}-{b['north']:.3f}-{b['west']:.3f}-{b['east']:.3f}"
