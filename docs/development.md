# Development

## Setup

```sh
npm install                         # Node 22.18+ (runs scripts/*.ts directly)
cd collector && uv sync && cd ..    # Python 3.12+, uv
cd routing && uv sync && cd ..      # only for the offline r5 commute grid (needs Java 21)
```

Optional: `docker compose up -d` runs the same dev server in a container on
`http://localhost:7368` (`RENT_OPEN_INSTANCE_DIR` and `RENT_OPEN_PORT` are
passed through).

## A working instance to develop against

The repo runs out of the box with `config.example.json` and no data: the page
loads with empty states. To see real content, make an instance outside the
repo and point every tool at it with an **absolute** path (npm scripts `cd`
into subfolders, so relative paths would break):

```sh
mkdir -p ~/rent-dev && cp config.example.json ~/rent-dev/config.json
export RENT_OPEN_INSTANCE_DIR=~/rent-dev
cd collector && uv run python -m rent_open_collector.collect rent-591 list \
  && uv run python -m rent_open_collector.collect rent-591 details --max-details 10 \
  && uv run python -m rent_open_collector.collect rent-591 build --no-jev && cd ..
cp -R examples/site-visit/* ~/rent-dev/data/ && npm run site-visits   # floor plan + 3D tour
npm run dev
```

A commute grid makes the map useful: `npm run build-commute-grid -- --max-elements 300`
with a Google key, or the r5 route in [commute.md](commute.md). Without one,
listings show "?" minutes and commute criteria stay "needs checking".

The dev server watches the instance's `config.json`, `data/listings/`,
commute grids, map layers and floor plans, so a collector run shows up on a
page reload. Bookmarks are written to `<instance>/data/bookmarks.json`; point
`RENT_OPEN_BOOKMARKS_PATH` at a copy when testing.

## Commands

| Command | What |
| --- | --- |
| `npm run dev` | Vite dev server with the bookmarks API, http://localhost:5173 |
| `npm run build` | Type check (`tsc`, unused variables are errors) + production bundle in `dist/` |
| `npm test` | `test-server` + `test-collector` |
| `npm run test-server` | Production server tests (`node --test`) |
| `npm run test-collector` | Collector tests (pytest, no network) |
| `npm run collect-daily` | Full collection, see [collecting-listings.md](collecting-listings.md) |
| `npm run rebuild-listings` | Re-judge all listings without fetching |
| `npm run site-visits` | Turn `data/site-visits/*.json` into listings |
| `npm run geocode-places` | Fill missing destination coordinates in config.json (Google) |
| `npm run build-commute-grid -- --max-elements N` | Google commute grid, resumable, capped |
| `npm run compute-commute-grid-r5 -- --date YYYY-MM-DD` | Offline r5 grid |
| `npm run build-map-overlays` | Rail, bus hub and landmark layers |
| `npm run deploy` | Production deploy ([deployment.md](deployment.md)) |

## Code map

See [architecture.md](architecture.md) for the data flow. Where to change what:

| To change | Edit |
| --- | --- |
| A setting | `config.example.json`, the reader (`src/config.ts` for the page, `collector/rent_open_collector/common.py` for Python, `routing/instance.py`, `scripts/instance.ts`) and [configuration.md](configuration.md) |
| UI text | `src/i18n/en.ts` (defines the keys and types) and `src/i18n/zh-TW.ts` (must have every key; `tsc` enforces it). Parameterised text is a function. |
| What counts as a match | `collector/rent_open_collector/criteria.py`, labels in `src/i18n/*`, then `npm run rebuild-listings` |
| Text rules and review notes | `listing_rules.py`; note wording in `messages.py` (en and zh-TW) |
| A rental site | `collector/rent_open_collector/sources/`, see [adding-a-source.md](adding-a-source.md) |
| Map, list, cards | `src/main.ts`, `src/listings.ts`, `src/listing-data.ts`, `src/style.css` |

## Conventions

- English code, comments and docs; UI strings only through `src/i18n/`.
- No city, person or threshold in code: everything search-specific comes from
  config. New settings need a default so existing configs keep working.
- JSON files are the database: write them atomically (`common.write_json`)
  and keep every long job resumable in chunks of under 10 minutes.
- Politeness toward the sites is not optional: 1 request per second per host
  (`PoliteClient`, `HostPacer`), robots.txt, no logins, no WAF bypassing.
- The repo is public: no `config.json`, `.env`, `data/` or unscrubbed pages.

## Testing the UI

Check every change at phone sizes, 393×570 and 375×540 (an iPhone in Chrome
after the browser bars), and on desktop, in both languages (the switch is at
the bottom of the map panel), with one person and with three. With
Chrome DevTools device emulation or any automation tool, set the viewport
after the page has loaded. Things that broke before: chip rows wider than
the screen (they scroll sideways by design), long English labels in the
four-button bar at 375 px, and the bottom sheet covering the map card.

The 3D tour can be driven from the console through
`document.querySelector("#house-tour").tour` (`walkTo`, `goToPhoto`, `look`, `here`).
