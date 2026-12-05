# Jev: text and photo questions

Jev is the TypeSafe "System One" classifier, used through the `jev-lite` Python
package with the API key `TYPESAFE_API_KEY` (instance `.env`). It does not write
text: given named inputs (`state`) and multiple-choice questions, it returns the
chosen option and the probability of every option. The collector uses it where
fixed rules are hard to write: free-form listing descriptions, and photos.

Structured fields (rent, area, floor, coordinates) are always parsed by code;
Jev never extracts, counts or computes.

## Where it is used

| Module | Question | Feeds |
| --- | --- | --- |
| `jev_text.py` | `unit_kind` (whole unit / independent suite / shared suite / room / not stated) | `unitKind` via `listing_rules.resolve_unit_kind` |
| `jev_text.py` | yes / no / not stated: `rooftop_addition`, `basement`, `sheet_metal_structure`, `illegal_partition`, `has_kitchen`, `has_balcony`, `tax_filing`, `duplex` | the exclusion flags, `hasKitchen`, `hasBalcony`, `taxDeductible`, `isDuplex` |
| `jev_photos.py` | `bed_placement`: separate room / open space / loft / not determinable | `bedPlacement` |
| `jev_photos.py` | `ac_type` (window type / split only / none visible) plus one yes/no per photo | `hasWindowAc` |

All text questions go in one request per listing (title, layout, floor, tags and
description as separate named fields). Each photo question is one request per
listing with up to 16 photos (`MAX_PHOTOS`), each scaled to a long side of 672 px
(Jev accepts 280–1568 px per side).

Design rules followed (from the `jev-lite` docs):

- Pin the model (`MODEL = "jev-1.14.0"` in `jev_text.py`), never a "latest" alias.
- Describe every option, and always offer an escape option (`not_stated`,
  `not_determinable`, `no_ac_visible`).
- Put the untrusted listing text in its own named field and say in the
  instructions that it is only evidence.
- Store the full probabilities, the request id and the model with each answer.

## Thresholds

| Answer | Kept when | Otherwise |
| --- | --- | --- |
| any text question | top option ≥ 0.8 (`CONFIDENT_PROBABILITY`) | `null` |
| shared unit | `shared_suite` + `room` ≥ 0.5 | source's `unitKind` (or `null` on shared-flat keywords) |
| duplex | yes ≥ 0.8 | `null` if yes ≥ 0.3, else `false` |
| bed placement | top option ≥ 0.8 | `null` (needs checking) |
| window AC | `window_type` ≥ 0.7 (`WINDOW_AC_PROBABILITY`) | `null`, never `false` |

Why these are conservative: see [criteria.md](criteria.md#conservative-photo-thresholds).

## Caching

Answers are stored in the listing file and reused on every rebuild:

- **Text** (`listing["jev"]`): keyed by `inputHash`, a SHA-256 of title, layout,
  floor, tags and description. Jev is asked again only when that text changes.
  A question added to `QUESTIONS` later is asked on its own for listings that
  lack it (`classify(only=[...])`); earlier answers stay and the extra request id
  goes in `followUpRequestIds`.
- **Photos** (`jevPhotos`, `jevWindowAc`): keyed by a hash of the question
  version and the local photo paths. A new photo, a removed photo or a version
  change triggers a new request.

Photo questions need downloaded photos, so a new listing gets its photo answers
on the build after the `photos` step. The daily run builds each source once more
after downloading photos for that reason.

### Bump the version when you change a photo question

The photo cache key includes `QUESTION_VERSION` (bed placement, now
`bed-placement-v1`) and `WINDOW_AC_QUESTION_VERSION` (`window-ac-v1`) in
`jev_photos.py`. If you change the wording, options or request shape of a photo
question, bump its constant; otherwise every cached answer is kept and the new
wording is never asked. Then rebuild (`collect all-sources build`).

Text questions are cached by input text only: after rewording one, clear the
`jev` field of the affected listings (or rename the question key, which makes it
"missing" and re-asks just that question).

The window-AC thresholds were measured with the overall question and the
per-photo questions in the same request; keep that shape if you change it.

## Running without a key

Pass `--no-jev` to `collect` or `daily`. The jev-lite client refuses to start
without `TYPESAFE_API_KEY`, so a build without the flag fails.

With `--no-jev`, answers already cached in a listing are kept; new listings get
none:

- `unitKind` comes from the site, and becomes `null` on shared-flat keywords.
- Kitchen comes from the site's cooking checkbox; balcony from the layout.
- `bedPlacement` stays `null`, so `requireSeparateBedroom` makes every listing
  "needs checking". Turn it off in `config.json` if you have no key.
- `hasWindowAc` stays `null`, so `rejectWindowAirConditioner` does nothing.

Later, run `collect all-sources build` with a key to fill in the answers.

## Cost and speed

Rough numbers measured on `jev-1.14.0` (check current pricing):

- Text: about 1–2k tokens per listing; tokens cost about US$0.04 per million.
- Photos: about US$0.0004 per listing per photo question (16 photos at 672 px),
  about 0.6 s median latency per listing.
- So a first full build of a thousand listings costs around a dollar; after
  that only new or changed listings are asked.

Transient errors (overload, 429, 5xx, connection) wait 30 / 60 / 120 / 240 s and
retry (`pipeline.RetryingJevCalls`). If it still fails, run with `--no-jev` and
rebuild later.

## Accuracy notes

- Bed placement, 32 hand-labelled listings: 26 matched; the rest were mostly
  "not determinable" (empty flats) or below 0.8, not wrong answers. A re-run
  gave the same answers with probabilities moving by up to 0.16.
- A source's room count is not a reliable signal for small flats: most
  "1 bedroom + 1 living room" listings of ~7–8 ping turned out to be lofts or
  open studios.
- Window AC: every listing at ≥ 0.6 had a window unit; errors began around
  0.5–0.6 (a neighbour's outdoor unit seen through the window, blurry photos).
