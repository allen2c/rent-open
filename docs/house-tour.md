# Site visits, floor plans and the 3D tour

A flat you have seen in person can be added as a **site visit**. Any listing with
a **floor plan** gets a top view in its detail view and a walk-through **3D
tour** (three.js, loaded only when opened).

## Try the example

`examples/site-visit/` holds a made-up flat with a floor plan and no photos:

```sh
mkdir -p <instance>/data
cp -R examples/site-visit/site-visits examples/site-visit/floor-plans <instance>/data/
cd collector && uv run python -m rent_open_collector.site_visit
npm run dev        # open the "site-visit-example-flat" listing, then its 3D tour
```

## Site visits

| Path (under `<instance>/data/`) | Content |
| --- | --- |
| `site-visits/<id>.json` | written by hand: what you saw |
| `listing-photos/site-visit-<id>/` | your photos |
| `listings/site-visit/<id>.json` | generated listing, id `site-visit-<id>` |
| `floor-plans/site-visit-<id>.json` | optional floor plan |

A visit file has `id`, `title`, `address`, `district`, `addedAt` (ISO time),
`description`, `facts` and `photos` (`[{"file", "caption"}]`). `facts` takes any
listing field ([listing-schema.md](listing-schema.md)): `rentTwd`, `areaPing`,
`hasElevator`, `bedPlacement`, `hasWindowAc`… Leave out anything you did not
see; it becomes `null` and shows as "needs checking".

`python -m rent_open_collector.site_visit` turns every visit into a normal
listing through the shared pipeline (address geocoding, commute estimate,
criteria) without Jev: the facts you saw win over anything derived. Rerun it after
editing a visit; the daily run never touches site visits.

Strip location data from photos first (`magick in.jpg -auto-orient -strip
-resize '1400x1400>' out.jpg`); like all of `data/`, they stay out of git.

## Floor plan format

`data/floor-plans/<listing id>.json`; the types are in `src/floor-plan.ts`.
Units are metres; x runs right, y runs up the page (towards the rear of the
flat). Top-level fields: `listingId`, `ceilingHeight`, `start {at, yaw}` (where
the tour begins), `edgeLabels {bottom, top}`, `spaces`, `walls`, `beams`,
`furniture`, `photos`.

| Element | Fields |
| --- | --- |
| Space | `id`, `name`, `kind` (`living` / `kitchen` / `bedroom` / `bathroom` / `balcony` / `storage` / `outside`), `polygon`, `label`; optional `inferred` (not photographed: hatched and marked as estimated), `walkable: false`, `ceilingHeight`, `note` |
| Wall | `id`, `axis` (`x` or `y`: walls run along one axis only), `at` (centre line), `span`, `thickness`, `openings` |
| Opening | `kind` (`door` / `window` / `sliding-door` / `grille` = balcony parapet with bars), `span` along the wall, `sill`, `head`; doors: `state` (`closed` blocks walking), `leaf {hinge: 0/1, into: 1/-1, open: 90/180, color}`; sliding doors: `openSpan` |
| Beam | `axis`, `at`, `span`, `drop`, `width` |
| Furniture | `name`, `label`, `boxes: [{box: [x0, y0, x1, y1], z: [bottom, top], color, glass?, material?}]`; `material`: `wood`, `fabric`, `plaid`, `patterned-tile` |
| Photo | `file` (a file in the listing's photo folder), `at`, `yaw` (degrees clockwise from the top of the plan), `caption`; `camera` and `size` are written by the calibration script |

Walls, closed doors, `walkable: false` spaces and furniture boxes with a bottom
below 0.9 m block walking.

### Working out a plan from photos

1. Identify each photo's room and fixed features (door frames, windows, beams).
2. Use objects seen in several photos as anchors; read wall directions from
   perspective; scale with known sizes (a door is about 2.05 m high).
3. Infer unphotographed rooms from the space left over and mark them `inferred`.
   Frames from a video (`ffmpeg -i in.mov -vf fps=1 frame-%03d.jpg`) fill gaps.

## The 3D tour

- Drag to turn, tap the floor (or a wall, a piece of furniture) to walk there,
  pinch or scroll to zoom, arrow keys to move, Esc or the back gesture to close.
- Phones: a joystick (forward/back, turn), a minimap that expands on tap, and
  device-orientation look-around (needs HTTPS).
- Camera icons mark photo points: tapping one walks to the camera's position and
  direction and shows the real photo full-screen; closing it returns to the
  same view in 3D. Photos are never blended into the model: the aim is a model
  that matches the photos, not photos pasted onto it.
- `src/house-tour-scene.ts` builds the model from the plan (textures, baked
  lighting); it redraws only on change and lowers resolution when slow.
- For automated checks: `document.querySelector("#house-tour").tour` has
  `here`, `canStandAt(x, y)`, `walkTo([x, y])`, `goToPhoto(i)`,
  `look(yaw, pitch)`, `standAt(x, y)`, `dock(i)` and `state()`.

## Calibrating photo cameras

`scripts/calibrate_floor_plan_photos.py` (run with `uv run`, which installs
numpy, scipy and pillow) solves where each photo was taken from, so the tour can
stand exactly there and photos become rulers for the model.

```sh
uv run scripts/calibrate_floor_plan_photos.py grid    <listing id> <out dir>   # photos with a pixel grid
uv run scripts/calibrate_floor_plan_photos.py solve   <listing id> [--write]   # fit cameras, print errors
uv run scripts/calibrate_floor_plan_photos.py overlay <listing id> <out dir>   # model edges drawn on photos
uv run scripts/calibrate_floor_plan_photos.py locate  <listing id> <photo no.> <plane> <x,y> ...
```

Correspondences go in `data/floor-plans/photo-points/<listing id>.json` as
`{"photos": {"<file>": {...}}}`, at least 3 points per photo:

| Field | Meaning |
| --- | --- |
| `fov` | vertical field of view in degrees, if the lens is known (a 26 mm-equivalent phone lens ≈ 67) |
| `within` | `[x0, y0, x1, y1]`: where the photographer stood |
| `start` | initial guess `{at, yaw}` |
| `points` | `{pixel: [x, y]}` plus `world: [x, y, z]`, or a wall face point (`wall`, `side`, `z`, and `along` or `opening` + `end`), or `on: [A, B]` (pixel lies on the line A–B); optional `weight` |

The fit is a pinhole camera with a robust least-squares loss, from several
starting guesses, softly assuming the camera is about 1.45 m high, held level,
and inside `within`. `solve --write` stores `camera` and `size` and moves the
photo's `at`/`yaw` to the solved camera; do not edit those by hand. `locate`
traces a pixel to a plane: `x=5.3` or `y=0.1` (a wall face), `z=0` (floor) or
`z=0.74` (a table top).

One lesson: fitting photos one at a time can look accurate while the plan is
wrong, because each camera drifts to make a wrong model look right. Signs: a
camera solved on the edge of `within`, or the same object measured at different
places from two photos. Then fix the plan, not the camera: solve the photos that
share objects together with one known dimension fixed (the script has no joint
solve yet; that is a good first contribution).
