# Criteria and duplicate posts

`collector/rent_open_collector/criteria.py` judges each listing at build time
and stores the result in its `criteria` field; posts of the same flat are
grouped in the frontend (`src/listing-data.ts`). After changing a setting or a
rule, rebuild without refetching:

```sh
cd collector && uv run python -m rent_open_collector.collect all-sources build
```

## Three outcomes

| Outcome | Meaning | Shown as |
| --- | --- | --- |
| passes | every checked criterion is confirmed | green |
| unknown ("needs checking") | at least one criterion cannot be decided from the listing: call or visit | orange, with the reasons |
| failed | at least one criterion is definitely not met | grey, with the reasons |

A `null` fact (the listing does not say) always goes to `unknown`, never to
`failed`: wrongly failing a good flat hides it for good; a phone call is cheap.

## Criterion settings

The settings live in `config.json` `criteria` ([configuration.md](configuration.md)).
Every setting is optional: missing, `null`, `false` or `[]` means "not checked".

| Setting | Criterion name(s) | When set |
| --- | --- | --- |
| `maxCommuteMinutesEachPerson` | `commute-<person id>` | fails above limit + 5 min; unknown from limit + 1 to limit + 5, or when the person's minutes are `null` |
| `acceptedUnitKinds` | `unit-kind` | fails when `unitKind` is not in the list; e.g. `["whole-unit", "independent-suite"]` |
| `requireElevator` / `requireBalcony` / `requireKitchen` | `elevator` / `balcony` / `kitchen` | fails on `false`, unknown on `null` |
| `requireSeparateBedroom` | `separate-bedroom` | needs `bedPlacement` `separate-room` or `loft`; `open-space` fails; `null` is unknown |
| `rejectWindowAirConditioner` | `no-window-ac` | fails only when `hasWindowAc` is `true`; never produces unknown |
| `maxMonthlyTotalTwd` | `total-monthly-price` | compares `totalMonthlyTwd` (rent + management fee). Sources also use it to filter their searches, so keep it set |
| `minAreaPing`, `minAreaPingDuplex` | `area` | see below |
| `excludeBuildingTypes` | `not-<type>` | any of `rooftop-addition`, `basement`, `sheet-metal-illegal-structure`, `illegal-partition`, `storefront`; fails on a `true` flag, unknown on `null` |
| `occupants {count, genders}` | `occupancy` | unknown (not failed) when the listing's `occupancyLimit` does not fit, e.g. 2 people vs 限單身, or a male occupant vs 限女 |

Two checks are always on, both unknown-only:

- `residential-use`: `legalUse` is commercial, office or industrial, or the
  description says office use only (many such flats are lived in: ask).
- `price-check`: the description quotes a rent over 10% above the price field
  (often the listed price is after a subsidy).

**Commute review margin.** Grid interpolation is only good to a few minutes,
hence the 5-minute band (`COMMUTE_REVIEW_MARGIN_MINUTES`). If the commute is
`approximate` (location only to a street, or geocoded), `limit − 4 … limit` is
unknown too.

### Area

The area is compared as the listing states it (no conversion between usable and
registered area). A 樓中樓 (two-level unit) has a second floor, so it may be
smaller on paper: `minAreaPingDuplex` (default: same as `minAreaPing`).

- `area ≥ minAreaPing` passes; `area < minAreaPingDuplex` fails.
- In between: passes if `isDuplex` is `true`, unknown if `null`, fails if `false`.
- No area stated: unknown.

`isDuplex` is `true` when the title, tags or description say 樓中樓 / 複層 / 夾層
or Jev answers yes with probability ≥ 0.8; `null` when Jev leans yes (≥ 0.3) but
is not sure; otherwise `false` (posters always advertise a duplex).

## Text rules

`listing_rules.py` catches what sites' checkboxes get wrong; when in doubt the
fact becomes `null` and a `reviewNotes` line says why.

| Rule | Effect |
| --- | --- |
| title says 店面 / 店舖 (shop) | `isStorefront: true` |
| ground floor and words like 商登, 美容, 工作室 | `isStorefront: null` |
| description says 禁開伙 / 無廚房 but the site ticked cooking | `hasKitchen: null` |
| 共生宅 / 雅房 / 分租套房 / 按房數 (shared-flat words) | `unitKind: null` unless Jev already judged it shared |
| Jev's `shared_suite` + `room` probabilities sum to ≥ 0.5 | `unitKind` = the larger of the two |

## Conservative photo thresholds

Two criteria come from Jev reading the photos ([jev.md](jev.md)). Both act only
when Jev is sure, because a wrong "no" hides a good flat while a missed one only
costs a look:

- **Bed placement, 0.8.** Below 0.8 `bedPlacement` is `null` (unknown). In a
  labelled sample, answers at ≥ 0.8 had no clear errors; most misses were Jev
  declining to answer (empty flats, no bedroom photo).
- **Window AC, 0.7.** Every hand-checked listing at ≥ 0.6 really had a window
  unit, and errors started around 0.5–0.6; re-runs drift by up to ~0.16, so 0.7
  leaves a margin. Below it `hasWindowAc` stays `null` and nothing happens:
  `hasWindowAc` is never `false`.

### "Surely rejected" listings are hidden

A listing with `bedPlacement: "open-space"` or `hasWindowAc: true` is not just
grey: the listings tab leaves it out (`surelyRejected` in `src/listing-data.ts`).
The file stays, and a bookmarked one still appears in the bookmarks tab.

## Duplicate posts

The same flat is often posted by several agents and sites, with slightly
different areas or heights. Two active posts match when they
are on the same `floor`, have a location each, and their total or rent is
within 1% (at least NT$200). Then four things are compared:

| Check | "Same" | "Possible" (area and distance: hard limits) |
| --- | --- | --- |
| `totalFloors` | equal | may differ |
| `rooms` | equal | may differ |
| area: closest pair among `areaPing`, `indoorPing`, `buildingPingExcludingCommon`, `rentedPing` | within 0.1 ping | within 8% |
| distance | ≤ 300 m | ≤ 1 km |

All four agree: same flat. Exactly one differs (within the looser limit):
possibly the same flat. Matches join into groups; the post with the most photos
represents the group, and the others are listed under it. If the posts in a
group disagree on any criterion other than commute, the whole group shows as
unknown, so a post saying "no kitchen" cannot hide behind one that passes.

`collector/rent_open_collector/duplicates.py` mirrors the rule for the daily
report ("new cross-source matches"); keep the two in step.
