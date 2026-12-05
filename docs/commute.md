# Commute grids and map layers

The map's travel-time bands and every listing's `commute` come from a **grid**:
transit minutes from evenly spaced points to each person's destination
(`config.json` `people[].destination`). A listing's minutes are interpolated
from the four grid points around it (`collector/rent_open_collector/commute.py`).

There are two ways to build a grid. Both write the same JSON shape into
`<instance>/data/`:

| File | Built by | Spacing | Cost |
| --- | --- | --- | --- |
| `commute-grid.json` | Google Routes API (`scripts/build-commute-grid.ts`) | `map.commuteGrid.stepMeters` (e.g. 1000 m) | paid per element; free tier |
| `commute-grid-r5.json` | r5py, offline (`routing/compute_commute_grid.py`) | `--step-meters` (default 250 m) | free; needs Java and ~1 GB of downloads |

You need one; prefer the finer, free r5 grid when your city has a GTFS feed.

## Which grid is used

- **Collector:** `commute-grid-r5.json` if it exists, else `commute-grid.json`
  (`commute.method`: `r5-static-gtfs-grid` / `google-grid-1km`). Rebuild
  listings after a new grid (`collect all-sources build`).
- **Frontend:** every `data/commute-grid*.json` is a selectable map source; the
  r5 grid is the default when present.

## Bounds and spacing

`map.commuteGrid.bounds` (south, north, west, east) is shared by both grids,
`slim_gtfs.py` and the map layers. `map.commuteGrid.stepMeters` is used only by
the Google grid; the r5 grid takes `--step-meters`. Points ≈ (north−south span ÷
step) × (east−west span ÷ step): the example config's bounds give about 160
points at 1000 m, 2,200 at 250 m. A listing outside the bounds gets `null`
minutes ("needs checking"), so cover every district you search.

## Google grid

```sh
npm run geocode-places                              # fill missing destination/place coordinates (optional)
npm run build-commute-grid -- --max-elements 500    # this run may bill at most 500 elements
```

- Needs `GOOGLE_MAPS_API_KEY` with the Routes API (and Geocoding API for
  `geocode-places`, or type `lat`/`lng` into `config.json` yourself).
- One **element** = one origin × one destination. A full grid costs
  points × people, plus `places` (map markers that get exact minutes).
- `--max-elements` is required. On top of it, the script never goes past
  9,000 elements a month (`MONTHLY_ELEMENT_CAP`; Google's free tier is 10,000
  per month for this SKU at the time of writing).
- Every billed request is recorded in `data/google-maps-usage.json`
  (`{"months": {"YYYY-MM": {"routes-compute-route-matrix-transit": n}}}`);
  that ledger is what the cap reads. Requests rejected with 429 are not billed
  and not recorded. New Cloud projects may have a low per-day quota to raise.
- Arrival: the next `commute.arrival` weekday and time in `region.timezone`.
- **Resumable:** the file is saved after every request, points that already
  have minutes are never fetched again, and elements that come back with an
  error stay pending for the next run. Run it again until "pending origins 0".
- **Adding a person** marks every point pending again, and a point is fetched
  for all destinations at once: budget points × (all people).
- Changing bounds or `stepMeters` makes the script refuse to continue; move the
  old file away to start a new grid.

## r5 grid (offline)

Requirements: Java 21 (the script sets `JAVA_HOME` to Homebrew's `openjdk@21`
if it is there; set it yourself elsewhere), `osmium-tool`, and `uv`.

1. Put the raw data under `<instance>/data/raw/` (gitignored):
   - an OpenStreetMap extract `openstreetmap-<name>/<file>.pbf`; for Taiwan,
     Geofabrik's `openstreetmap-taiwan/taiwan-latest.osm.pbf`;
   - GTFS zips `gtfs-<name>/<file>.zip`; for Taiwan, the national static GTFS
     from TDX (the Ministry of Transportation's open data platform; free
     account) as `gtfs-taiwan-national-tdx-mirror/tw-gtfs.zip`.
   The map layers expect exactly these two Taiwan file names.
2. Slim the GTFS to your bounds. The national feed is ~0.5 GB zipped and ~8 GB
   unzipped, mostly fare tables R5 does not need:

   ```sh
   cd routing && uv run python slim_gtfs.py <instance>/data/raw/gtfs-taiwan-national-tdx-mirror/tw-gtfs.zip
   ```

   It writes `data/raw/gtfs-slim/gtfs-slim-<bounds>.zip` (skipped if present;
   `--force` rebuilds), which the grid script picks up automatically.
3. Compute the grid with a weekday inside the feed's service dates:

   ```sh
   cd routing && uv run python compute_commute_grid.py --date 2026-03-11 --step-meters 250
   ```

- Travel time: median over departures every minute from `--departure` (08:00)
  for `--window-minutes` (60), walk + transit, up to `--max-minutes` (120); a
  departure window, unlike the Google grid's arrival time.
- **Chunked and resumable:** origins run in chunks of `--chunk-size` (1500);
  each finished chunk is saved under
  `data/cache/commute-grid-r5-chunks-<bounds>-<people>-<date>-<time>-<step>m/`
  and skipped on re-run. Changing the bounds, people, date, departure or step
  starts a new chunk folder. Lower `--chunk-size` if a chunk runs long.
- GTFS calendars expire after a month or two: if results come back empty,
  get a new feed and a new `--date`.
- Attribution: © OpenStreetMap contributors (ODbL); credit your GTFS provider (TDX asks to be).

## Map layers

```sh
cd routing && uv run python build_map_overlays.py          # all layers
cd routing && uv run python build_map_overlays.py --only landmarks
```

Writes `<instance>/data/map-overlays/`: `rail-lines.geojson` (metro, light rail,
railway; official colours), `rail-stations.geojson`, `bus-hubs.geojson` (the 25
stops with the most city bus routes) and `landmarks.geojson`. It reads the TDX
GTFS and the clipped OSM file the r5 grid makes, so run that first. Settings
(`config.json` `map.overlays`):

| Key | Meaning |
| --- | --- |
| `busRoutePrefixes` | city bus `route_id` prefixes (TDX city codes, e.g. `TPE`, `NWT`, `TXG`, `KHH`) |
| `busHubBounds` | optional; where to look for bus hubs (default: the grid bounds) |
| `landmarks` | `[{"label", "osmNames": [...]}]`: OSM names to look up and label on the map |

The frontend shows whichever layer files exist; all are optional.

Coverage depends on the national feed: rail lines are named for the Taipei
area metros, Taoyuan airport MRT, Kaohsiung metro and light rail, TRA and
THSR. Some cities' buses have routes but no trips in the feed (Kaohsiung's,
in the copy tested), which leaves the bus hub layer empty there.
