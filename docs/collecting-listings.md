# Collecting listings

```sh
npm run collect-daily            # every enabled source: list, details, build, photos, build again, report
npm run collect-daily -- --no-photos --no-jev
npm run rebuild-listings         # re-judge every listing from the saved pages, no fetching
```

`collect-daily` is `cd collector && uv run python -m rent_open_collector.daily`.
It is resumable: raw pages are saved as they arrive, details are fetched only
when new or older than 72 hours, photos download in checkpointed chunks of 30
listings, and Jev answers are cached. Stop it at any time and run it again.
A first run in a big city takes a few hours, mostly photos (1 request per
second per photo host); later runs only fetch what changed. The report is
written to `<instance>/data/raw/runs/`.

One source at a time:

```sh
cd collector
uv run python -m rent_open_collector.collect rent-591 list      # or details, build, photos, all
uv run python -m rent_open_collector.collect all-sources build  # = npm run rebuild-listings
```

Jev (LLM reading of text and photos) runs only when `TYPESAFE_API_KEY` is in
the instance `.env`; without it the collector uses text rules alone and the
photo questions (separate bedroom, window AC) stay "needs checking". See
[jev.md](jev.md).

## Sources and cities

`region.city` decides which sources run: a source that cannot search your
city is skipped with a note in the log. `sources.enabled` narrows it further.

| Source id | Site | Cities |
| --- | --- | --- |
| `rent-591` | 591 租屋網 | all 22 |
| `sinyi` | 信義房屋 Sinyi Realty | 21 (not 連江縣) |
| `housefun` | 好房網 HouseFun | all 22 |
| `hbhousing` | 住商不動產 HB Housing | all 22 |
| `chinatrust-housing` | 中信房屋 CTBC Housing | all 22 |
| `century21` | 21世紀不動產 Century 21 | all 22 |
| `taiwan-realty` | 台灣房屋 Taiwan Realty | all 22 |
| `zuyou-rental-platform` | 租寓 Zuyou | all 22 (one nationwide list, filtered by address) |
| `jgb-smart-property` | JGB 智慧租屋 | all 22 |
| `taipei-rental-management` | 臺北市社會住宅包租代管 | 臺北市 only |

The city and district codes come from each site's own lookup tables
(`collector/rent_open_collector/sources/*_regions.json`) and from the official
postal-code list (`taiwan_regions.json`); a test checks that every table
covers exactly the official districts. **Live-tested: 臺北市 and 新北市.**
Other cities use the same tables but have not been run end to end; if a site
returns nothing for your city, check its search URL in the log first.

Known limits: in 新竹市 and 嘉義市 all districts share one postal code, so
`sinyi` searches the whole city there (`hbhousing` filters districts itself).
An empty `region.districts` searches the whole city on every source.

## Privacy

Raw pages and listings contain landlords' and agents' names and phone
numbers. They stay in `<instance>/data/`, which is gitignored. Test fixtures
are the only raw pages in the repo, and only after
`collector/tests/scrub_fixture.py` (see [adding-a-source.md](adding-a-source.md)).

## When a source breaks

Sites change their pages. The log names the source and the step; one failing
source never stops the others. Typical fixes: a renamed field in `normalize`
(compare a fresh raw page with the fixture), a new search URL shape in
`fetch_list`. Re-run that source with `collect <source> all`, then update its
fixture and test.
