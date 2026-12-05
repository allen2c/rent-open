"""Daily listing collection: run every source end to end and report what changed.

Each step runs in chunks that finish in a few minutes and can be re-run: an
interrupted run resumes where it stopped (details and photos already on disk
are skipped, Jev answers are cached by input hash). Each source is built
once more after its photos download, so new listings get the photo question.

Usage (from collector/):
  uv run python -m rent_open_collector.daily              # full daily run
  uv run python -m rent_open_collector.daily --no-photos  # skip photo downloads
Report: data/raw/runs/<date-time>-daily-collection.md (also printed).
"""

from __future__ import annotations

import argparse
import shutil
import time
import traceback
from types import ModuleType

from . import duplicates, pipeline
from .common import DATA, people, list_snapshot, log, out_dir, raw_dir, read_json, write_json
from .sources import configured_sources

RUNS_DIR = DATA / "raw" / "runs"
DETAIL_CHUNK = 300  # ~5 min at 1 request / second
PHOTO_CHUNK = 30  # ~15 photos each at 1 request/s per photo host: under 10 min, then a checkpoint


def snapshot(source: ModuleType) -> dict[str, dict]:
    """Minimal state per listing, to diff before and after a run."""
    state = {}
    for path in out_dir(source.SOURCE).glob("*.json"):
        listing = read_json(path)
        state[listing["id"]] = {
            "title": listing.get("title"),
            "total": listing.get("totalMonthlyTwd"),
            "passes": listing.get("criteria", {}).get("passes"),
            "status": listing.get("listingStatus"),
            "district": listing.get("district"),
            "commute": listing.get("commute") or {},
            "url": listing.get("url"),
        }
    return state


def describe(item: dict) -> str:
    commute = item["commute"]
    return (
        f"{item['total'] or '?':>6} TWD · {item['district'] or '?'} · "
        + " / ".join(f"{person['name']} {commute.get(person['id'], '?')}" for person in people()) + " min · "
        f"{(item['title'] or '')[:28]} · {item['url']}"
    )


def run_source(source: ModuleType, with_photos: bool, use_jev: bool) -> dict:
    name = source.SOURCE
    before = snapshot(source)
    if list_snapshot(name).exists():
        history = raw_dir(name) / "list-history"
        history.mkdir(parents=True, exist_ok=True)
        shutil.copy(list_snapshot(name), history / f"{time.strftime('%Y-%m-%d-%H%M')}-before-run.json")

    log(f"{name}: list")
    items = source.fetch_list()
    log(f"{name}: details")
    while (remaining := source.fetch_details(DETAIL_CHUNK, refresh_hours=72)) > 0:
        log(f"{name}: details chunk done, {remaining} still pending")
    log(f"{name}: build")
    pipeline.build(source, use_jev, workers=6)
    if with_photos:
        log(f"{name}: photos")
        while (remaining := pipeline.download_photos(source, PHOTO_CHUNK, workers=6)) > 0:
            log(f"{name}: photos chunk done, {remaining} listings still pending")
        if use_jev:  # the bed-placement question reads downloaded photos; answers are cached
            log(f"{name}: build again for photo questions")
            pipeline.build(source, use_jev, workers=6)
    after = snapshot(source)

    active_after = {k: v for k, v in after.items() if v["status"] == "active"}
    new_ids = [k for k in active_after if k not in before]
    removed = [v for k, v in after.items() if v["status"] == "removed" and before.get(k, {}).get("status") == "active"]
    price_changes = [
        (before[k], v) for k, v in active_after.items() if k in before and before[k]["total"] != v["total"]
    ]
    newly_passing = [v for k, v in active_after.items() if v["passes"] and not before.get(k, {}).get("passes")]
    return {
        "source": name,
        "sourceName": source.NAME,
        "listed": len(items),
        "active": len(active_after),
        "passing": sum(1 for v in active_after.values() if v["passes"]),
        "newIds": new_ids,
        "new": [active_after[k] for k in new_ids],
        "removed": removed,
        "priceChanges": price_changes,
        "newlyPassing": newly_passing,
    }


def cross_source_report(results: list[dict]) -> list[str]:
    """New posts that match a flat already posted on another source."""
    everything = [read_json(p) for s in configured_sources() for p in out_dir(s.SOURCE).glob("*.json")]
    by_id = {l["id"]: l for l in everything}
    new = [by_id[i] for r in results for i in r.get("newIds", []) if i in by_id]
    matches = duplicates.cross_source_matches(new, everything)
    if not matches:
        return []
    lines = ["## New cross-source duplicates", ""]
    for listing, other, kind in matches[:30]:
        label = "same flat" if kind == "same" else "maybe the same flat"
        lines.append(f"- {label}: {listing['url']} ↔ {other['url']} ({other.get('totalMonthlyTwd')} TWD, {other.get('title', '')[:20]})")
    return lines + [""]


def report_markdown(results: list[dict], started: float) -> str:
    lines = [f"# Daily listing collection {time.strftime('%Y-%m-%d %H:%M')}", "", f"Took {(time.time() - started) / 60:.1f} min", ""]
    for r in results:
        if r.get("error"):
            lines += [f"## {r['sourceName']}", "", f"- Failed: {r['error']}", ""]
            continue
        lines += [
            f"## {r['sourceName']}",
            "",
            f"- Listed {r['listed']}, active {r['active']}, matching {r['passing']}",
            f"- New {len(r['new'])}, removed {len(r['removed'])}, price changes {len(r['priceChanges'])}, newly matching {len(r['newlyPassing'])}",
            "",
        ]
        if r["newlyPassing"]:
            lines += ["### Newly matching", ""] + [f"- {describe(v)}" for v in r["newlyPassing"][:30]] + [""]
        if r["priceChanges"]:
            lines += ["### Price changes", ""] + [
                f"- {b['total']} → {describe(a)}" for b, a in r["priceChanges"][:30]
            ] + [""]
        if r["removed"]:
            lines += ["### Removed", ""] + [f"- {describe(v)}" for v in r["removed"][:30]] + [""]
    return "\n".join(lines + cross_source_report(results))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-photos", action="store_true")
    parser.add_argument("--no-jev", action="store_true")
    args = parser.parse_args()
    started = time.time()
    results = []
    use_jev = pipeline.jev_enabled(not args.no_jev)
    for source in configured_sources():  # one failing source must not stop the others
        try:
            results.append(run_source(source, with_photos=not args.no_photos, use_jev=use_jev))
        except Exception as error:  # noqa: BLE001 - reported, then the next source runs
            log(f"{source.SOURCE}: FAILED {error!r}")
            traceback.print_exc()
            results.append({"source": source.SOURCE, "sourceName": source.NAME, "error": repr(error)})
    markdown = report_markdown(results, started)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d-%H%M")
    (RUNS_DIR / f"{stamp}-daily-collection.md").write_text(markdown + "\n")
    write_json(RUNS_DIR / f"{stamp}-daily-collection.json", {
        "startedAt": started,
        "results": results,
    })
    print(markdown)


if __name__ == "__main__":
    main()
