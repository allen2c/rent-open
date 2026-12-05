"""Run one collection step for one source.

Steps (each resumable, each run stays under ~10 minutes with the defaults):
  list     fetch every search-result page
  details  fetch detail pages for new / stale listings (--max-details per run)
  build    normalize raw -> data/listings/<source>/<id>.json, Jev, commute, criteria
  photos   download listing photos (--max-listings per run)
  all      list + details + build

Usage (from collector/):
  uv run python -m rent_open_collector.collect rent-591 build
  uv run python -m rent_open_collector.collect all-sources build   # every configured source

all-sources runs the sources that cover config.json region.city and are in
sources.enabled; naming a source that is left out stops with the reason.
"""

from __future__ import annotations

import argparse

from . import pipeline
from .common import city
from .sources import BY_ID, configured_sources, enabled_setting, skip_reason


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", choices=[*BY_ID, "all-sources"])
    parser.add_argument("step", choices=["list", "details", "build", "photos", "all"])
    parser.add_argument("--max-details", type=int, default=400)
    parser.add_argument("--refresh-hours", type=float, default=72)
    parser.add_argument("--max-listings", type=int, default=100)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--no-jev", action="store_true")
    args = parser.parse_args()
    if args.source == "all-sources":
        sources = list(configured_sources())
    else:
        reason = skip_reason(BY_ID[args.source], city(), enabled_setting())
        if reason:
            parser.exit(1, f"{args.source}: {reason}\n")
        sources = [BY_ID[args.source]]
    for source in sources:
        if args.step in ("list", "all"):
            source.fetch_list()
        if args.step in ("details", "all"):
            source.fetch_details(args.max_details, args.refresh_hours)
        if args.step in ("build", "all"):
            pipeline.build(source, not args.no_jev, args.workers)
        if args.step == "photos":
            pipeline.download_photos(source, args.max_listings, args.workers)


if __name__ == "__main__":
    main()
