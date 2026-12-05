# /// script
# requires-python = ">=3.12"
# dependencies = ["numpy>=2", "scipy>=1.14", "pillow>=11"]
# ///
"""Work out where each visit photo was taken from, for the 3D house tour.

With each photo's camera known (position, direction, field of view), the photo becomes a
ruler for the model: the tour (src/house-tour.ts) can stand exactly where it was taken, the
model's edges can be drawn over it, and a pixel can be traced back to a spot in the flat.
This script solves the cameras from a few hand-picked points per photo (a pixel in the photo
and the matching spot in the floor plan) and writes them into the floor plan file.

    uv run scripts/calibrate_floor_plan_photos.py grid    <listing id> <out dir>
    uv run scripts/calibrate_floor_plan_photos.py solve   <listing id> [--write]
    uv run scripts/calibrate_floor_plan_photos.py overlay <listing id> <out dir> [photo number ...]
    uv run scripts/calibrate_floor_plan_photos.py locate  <listing id> <photo number> <plane> <pixel x,y> ...

grid:    each photo with a labelled pixel grid, for reading off pixel positions.
solve:   fit the cameras; prints the error of every point; --write saves them.
overlay: each photo with the model's edges drawn over it by the fitted camera
         (walls white, openings cyan, furniture orange, beams magenta), to check by eye.
locate:  where in the flat a pixel is, given the plane it lies on: x=5.3 or y=0.1 (a wall
         face) or z=0 (the floor, a table top). For measuring furniture off a photo.

Points live in <instance>/data/floor-plans/photo-points/<listing id>.json. See
docs/house-tour.md.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.optimize import least_squares

import os

ROOT = Path(os.environ.get("RENT_OPEN_INSTANCE_DIR") or Path(__file__).resolve().parent.parent).resolve()
PLAN_DIR = ROOT / "data" / "floor-plans"
PHOTO_DIR = ROOT / "data" / "listing-photos"

# Soft expectations that keep a fit with few points sensible. A phone is held at about
# chest to eye height and close to level; none of this is forced.
EXPECTED_CAMERA_HEIGHT = 1.45
CAMERA_HEIGHT_TOLERANCE = 0.35
ROLL_TOLERANCE_DEGREES = 4.0
FIELD_OF_VIEW_STARTS = (50.0, 67.0, 85.0, 105.0)  # vertical degrees
OUTSIDE_PENALTY_PER_METER = 40.0  # as much as a 40% miss in the photo: effectively a wall


def load(listing_id: str):
    plan = json.loads((PLAN_DIR / f"{listing_id}.json").read_text())
    points_path = PLAN_DIR / "photo-points" / f"{listing_id}.json"
    points = json.loads(points_path.read_text()) if points_path.exists() else {"photos": {}}
    return plan, points


# --- the plan as 3D boxes and edges --------------------------------------------------


def wall_face(plan, ref) -> list[float]:
    """A spot on a wall face: {"wall", "side": 1|-1|0, "along" | "opening"+"end", "z"}."""
    wall = next(w for w in plan["walls"] if w["id"] == ref["wall"])
    opening = wall["openings"][ref["opening"]] if "opening" in ref else None
    along = opening["span"][ref["end"]] if opening else ref["along"]
    z = ref["z"]
    if z == "floor":
        z = 0.0
    elif z == "ceiling":
        z = plan["ceilingHeight"]
    elif z == "head":
        z = opening.get("head", 2.05)
    elif z == "sill":
        z = opening.get("sill", 0.0)
    across = wall["at"] + ref.get("side", 0) * wall["thickness"] / 2
    return [along, across, z] if wall["axis"] == "x" else [across, along, z]


def world_point(plan, point) -> np.ndarray:
    return np.array(point["world"] if "world" in point else wall_face(plan, point), dtype=float)


def is_line(point) -> bool:
    """{"pixel", "on": [A, B]}: the pixel lies somewhere on the 3D line through A and B
    (a door jamb cut off by the photo's edge, the foot of a wall behind furniture)."""
    return "on" in point


def wall_rect(wall, span):
    lo, hi = wall["at"] - wall["thickness"] / 2, wall["at"] + wall["thickness"] / 2
    return (span[0], lo, span[1], hi) if wall["axis"] == "x" else (lo, span[0], hi, span[1])


def minus_spans(span, holes):
    parts, start = [], span[0]
    for a, b in sorted(holes):
        if a > start:
            parts.append((start, min(a, span[1])))
        start = max(start, b)
    if start < span[1]:
        parts.append((start, span[1]))
    return parts


def plan_boxes(plan):
    """(kind, [x0, y0, z0, x1, y1, z1]) for everything solid; same pieces the tour draws."""
    height = plan["ceilingHeight"]
    boxes = []
    for wall in plan["walls"]:
        half = wall["thickness"] / 2
        openings = wall.get("openings", [])
        for span in minus_spans((wall["span"][0] - half, wall["span"][1] + half), [o["span"] for o in openings]):
            x0, y0, x1, y1 = wall_rect(wall, span)
            boxes.append(("wall", [x0, y0, 0, x1, y1, height]))
        for o in openings:
            x0, y0, x1, y1 = wall_rect(wall, o["span"])
            sill, head = o.get("sill", 0.0), o.get("head", 2.05)
            if sill > 0:
                boxes.append(("opening", [x0, y0, 0, x1, y1, sill]))
            if head < height:
                boxes.append(("opening", [x0, y0, head, x1, y1, height]))
    for beam in plan.get("beams", []):
        lo, hi = beam["at"] - beam["width"] / 2, beam["at"] + beam["width"] / 2
        a, b = beam["span"]
        rect = (a, lo, b, hi) if beam["axis"] == "x" else (lo, a, hi, b)
        boxes.append(("beam", [rect[0], rect[1], height - beam["drop"], rect[2], rect[3], height]))
    for item in plan["furniture"]:
        for part in item["boxes"]:
            x0, y0, x1, y1 = part["box"]
            boxes.append(("furniture", [x0, y0, part["z"][0], x1, y1, part["z"][1]]))
    return boxes


def box_edges(box):
    x0, y0, z0, x1, y1, z1 = box
    corners = [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    edges = []
    for i, a in enumerate(corners):
        for b in corners[i + 1 :]:
            if sum(p != q for p, q in zip(a, b)) == 1:
                edges.append((a, b))
    return edges


# --- the camera ------------------------------------------------------------------------


def camera_axes(yaw, pitch, roll):
    """Right, up, forward in plan coordinates (x right, y up the plan, z up); radians."""
    forward = np.array([math.sin(yaw) * math.cos(pitch), math.cos(yaw) * math.cos(pitch), math.sin(pitch)])
    level_right = np.array([math.cos(yaw), -math.sin(yaw), 0.0])
    level_up = np.cross(level_right, forward)
    right = math.cos(roll) * level_right + math.sin(roll) * level_up
    up = -math.sin(roll) * level_right + math.cos(roll) * level_up
    return right, up, forward


def project(camera, size, points):
    """Pixels of world points (N×3) and their depth along the view direction."""
    x, y, z, yaw, pitch, roll, fov = camera
    right, up, forward = camera_axes(yaw, pitch, roll)
    relative = np.atleast_2d(points) - np.array([x, y, z])
    depth = relative @ forward
    focal = (size[1] / 2) / math.tan(fov / 2)
    safe = np.where(np.abs(depth) < 1e-6, 1e-6, depth)
    return np.stack([size[0] / 2 + focal * (relative @ right) / safe, size[1] / 2 - focal * (relative @ up) / safe], axis=1), depth


def line_distance(camera, size, pixel, a, b):
    """Distance in pixels from `pixel` to the image of the 3D line through a and b."""
    x, y, z, yaw, pitch, roll, fov = camera
    right, up, forward = camera_axes(yaw, pitch, roll)
    focal = (size[1] / 2) / math.tan(fov / 2)

    def homogeneous(point):  # pixel = (h0 / h2, h1 / h2); fine for points behind the camera too
        relative = point - np.array([x, y, z])
        depth = relative @ forward
        return np.array([focal * (relative @ right) + size[0] / 2 * depth, -focal * (relative @ up) + size[1] / 2 * depth, depth])

    line = np.cross(homogeneous(a), homogeneous(b))
    norm = math.hypot(line[0], line[1]) or 1e-9
    return (line[0] * pixel[0] + line[1] * pixel[1] + line[2]) / norm


def point_errors(plan, camera, size, entry):
    """Pixel error of every picked point (lines: distance to the line)."""
    errors = []
    for point in entry["points"]:
        pixel = np.array(point["pixel"], dtype=float)
        if is_line(point):
            a, b = (world_point(plan, end) for end in point["on"])
            errors.append([line_distance(camera, size, pixel, a, b), 0.0])
        else:
            projected, _ = project(camera, size, world_point(plan, point))
            errors.append(list(projected[0] - pixel))
    return np.array(errors)


def solve_photo(plan, photo, entry, size):
    world = np.array([world_point(plan, p) for p in entry["points"] if not is_line(p)])
    weights = np.array([p.get("weight", 1.0) for p in entry["points"]])
    start_position = entry.get("start", {}).get("at", photo["at"])
    if entry.get("within"):
        x0, y0, x1, y1 = entry["within"]
        start_position = [min(max(start_position[0], x0), x1), min(max(start_position[1], y0), y1)]
    start_yaw = math.radians(entry.get("start", {}).get("yaw", photo["yaw"]))
    fixed_fov = entry.get("fov")  # vertical degrees, when the lens is known
    height_prior = entry.get("height", EXPECTED_CAMERA_HEIGHT)
    within = entry.get("within")  # [x0, y0, x1, y1]: the part of the flat the photo was taken from

    def residuals(params):
        camera = params if fixed_fov is None else [*params, math.radians(fixed_fov)]
        depth = project(camera, size, world)[1] if len(world) else np.array([1.0])
        error = (point_errors(plan, camera, size, entry) / size[1] * 100) * weights[:, None]  # percent of the photo height
        behind = np.minimum(depth, 0.05) - 0.05
        outside = 0.0
        if within:
            outside = math.hypot(
                max(within[0] - camera[0], 0.0, camera[0] - within[2]),
                max(within[1] - camera[1], 0.0, camera[1] - within[3]),
            )
        return np.concatenate([
            error.ravel(),
            behind * 100,
            [outside * OUTSIDE_PENALTY_PER_METER],
            [(camera[2] - height_prior) / CAMERA_HEIGHT_TOLERANCE, math.degrees(camera[5]) / ROLL_TOLERANCE_DEGREES * 1.5],
        ])

    best = None
    for fov in [fixed_fov] if fixed_fov else FIELD_OF_VIEW_STARTS:
        for pitch in (0.0, -0.25, 0.25):
            start = [start_position[0], start_position[1], height_prior, start_yaw, pitch, 0.0]
            if fixed_fov is None:
                start.append(math.radians(fov))
            lower = [-5, -5, 0.3, -math.inf, -1.4, -0.5] + ([math.radians(30)] if fixed_fov is None else [])
            upper = [15, 15, 2.6, math.inf, 1.4, 0.5] + ([math.radians(125)] if fixed_fov is None else [])
            fit = least_squares(residuals, start, bounds=(lower, upper), loss="soft_l1", f_scale=2.0)
            if best is None or fit.cost < best.cost:
                best = fit
    camera = list(best.x) if fixed_fov is None else [*best.x, math.radians(fixed_fov)]
    errors = np.linalg.norm(point_errors(plan, camera, size, entry), axis=1) / size[1] * 100
    return camera, errors


def camera_record(camera):
    x, y, z, yaw, pitch, roll, fov = camera
    return {
        "position": [round(x, 3), round(y, 3), round(z, 3)],
        "yaw": round(math.degrees(yaw) % 360, 2),
        "pitch": round(math.degrees(pitch), 2),
        "roll": round(math.degrees(roll), 2),
        "fov": round(math.degrees(fov), 2),
    }


def camera_from_record(record):
    return [*record["position"], math.radians(record["yaw"]), math.radians(record["pitch"]), math.radians(record["roll"]), math.radians(record["fov"])]


# --- commands --------------------------------------------------------------------------


def photo_path(listing_id, file):
    return PHOTO_DIR / listing_id / file


def font(size):
    for name in ("/System/Library/Fonts/Helvetica.ttc", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def command_grid(listing_id, out_dir):
    plan, _ = load(listing_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    for photo in plan["photos"]:
        image = Image.open(photo_path(listing_id, photo["file"])).convert("RGB")
        width, height = image.size
        scale = 1400 / height
        step = 20 if height <= 600 else 50
        big = image.resize((round(width * scale), 1400), Image.LANCZOS)
        draw = ImageDraw.Draw(big, "RGBA")
        label = font(15)
        for value in range(0, width, step):
            major = value % (step * 2) == 0
            draw.line([(value * scale, 0), (value * scale, 1400)], fill=(255, 0, 0, 150 if major else 70), width=1)
            if major:
                for at in (2, 690, 1380):
                    draw.text((value * scale + 2, at), str(value), fill=(255, 255, 0, 255), font=label, stroke_width=2, stroke_fill=(0, 0, 0, 255))
        for value in range(0, height, step):
            major = value % (step * 2) == 0
            draw.line([(0, value * scale), (big.width, value * scale)], fill=(0, 120, 255, 150 if major else 70), width=1)
            if major:
                for at in (2, big.width // 2, big.width - 40):
                    draw.text((at, value * scale + 1), str(value), fill=(0, 255, 255, 255), font=label, stroke_width=2, stroke_fill=(0, 0, 0, 255))
        big.save(out_dir / f"grid-{photo['file'][:2]}.jpg", quality=88)
    print(f"wrote {len(plan['photos'])} grids to {out_dir}")


def command_solve(listing_id, write):
    plan, points = load(listing_id)
    for photo in plan["photos"]:
        entry = points["photos"].get(photo["file"])
        if not entry or len(entry.get("points", [])) < 3:
            print(f"{photo['file'][:2]}  (fewer than 3 points; skipped)")
            continue
        size = Image.open(photo_path(listing_id, photo["file"])).size
        camera, errors = solve_photo(plan, photo, entry, size)
        record = camera_record(camera)
        photo["camera"] = record
        photo["size"] = list(size)
        # the fan drawn on the top view follows the camera
        photo["at"] = [round(record["position"][0], 2), round(record["position"][1], 2)]
        photo["yaw"] = round(record["yaw"])
        worst = int(np.argmax(errors))
        print(
            f"{photo['file'][:2]}  at ({record['position'][0]:.2f}, {record['position'][1]:.2f}, {record['position'][2]:.2f})"
            f" yaw {record['yaw']:.0f} pitch {record['pitch']:.0f} roll {record['roll']:.1f} fov {record['fov']:.0f}"
            f"  error mean {errors.mean():.1f}% max {errors.max():.1f}% ({entry['points'][worst].get('note', worst)})"
        )
        if "--verbose" in sys.argv:
            for point, error in zip(entry["points"], errors):
                print(f"      {error:5.1f}%  {point.get('note', '')}")
    if write:
        path = PLAN_DIR / f"{listing_id}.json"
        lines = path.read_text().split("\n")
        for photo in plan["photos"]:
            if "camera" not in photo:
                continue
            index = next(i for i, line in enumerate(lines) if f'"file": "{photo["file"]}"' in line)
            comma = "," if lines[index].rstrip().endswith(",") else ""
            indent = lines[index][: len(lines[index]) - len(lines[index].lstrip())]
            lines[index] = indent + one_line_json(photo) + comma
        path.write_text("\n".join(lines))
        print("saved cameras into the floor plan")


def one_line_json(value) -> str:
    """JSON on one line in the plan file's hand-written style: { "key": value, ... }."""
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{json.dumps(k)}: {one_line_json(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(one_line_json(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def visible(camera_position, points, boxes):
    """Which points the camera can see (no box in between)."""
    origin = np.array(camera_position)
    direction = points - origin
    seen = np.ones(len(points), dtype=bool)
    with np.errstate(divide="ignore", invalid="ignore"):
        inverse = 1.0 / direction
        for box in boxes:
            lo, hi = np.array(box[:3]), np.array(box[3:])
            t1, t2 = (lo - origin) * inverse, (hi - origin) * inverse
            near = np.nanmax(np.minimum(t1, t2), axis=1)
            far = np.nanmin(np.maximum(t1, t2), axis=1)
            seen &= ~((near < far) & (far > 0) & (near < 0.985) & (near > 1e-4))
    return seen


COLORS = {"wall": (255, 255, 255), "opening": (0, 229, 255), "furniture": (255, 150, 0), "beam": (255, 0, 255)}


def command_overlay(listing_id, out_dir, only):
    plan, points = load(listing_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    boxes = plan_boxes(plan)
    solid = [box for _, box in boxes]
    for photo in plan["photos"]:
        number = photo["file"][:2]
        if only and number not in only:
            continue
        if "camera" not in photo:
            continue
        camera = camera_from_record(photo["camera"])
        image = Image.open(photo_path(listing_id, photo["file"])).convert("RGB")
        size = image.size
        scale = 1100 / size[1]
        big = image.resize((round(size[0] * scale), 1100), Image.LANCZOS)
        draw = ImageDraw.Draw(big, "RGBA")
        for kind, box in boxes:
            for a, b in box_edges(box):
                samples = np.linspace(np.array(a, dtype=float), np.array(b, dtype=float), 25)
                pixels, depth = project(camera, size, samples)
                shown = (depth > 0.08) & visible(camera[:3], samples, solid)
                for i in range(len(samples) - 1):
                    if shown[i] and shown[i + 1]:
                        draw.line([tuple(pixels[i] * scale), tuple(pixels[i + 1] * scale)], fill=(*COLORS[kind], 210), width=2)
        entry = points["photos"].get(photo["file"], {})
        for index, point in enumerate(entry.get("points", [])):
            picked = np.array(point["pixel"]) * scale
            draw.ellipse([*(picked - 5), *(picked + 5)], outline=(255, 255, 0, 255), width=2)
            if not is_line(point):
                fitted = project(camera, size, world_point(plan, point))[0][0] * scale
                draw.line([tuple(picked), tuple(fitted)], fill=(255, 0, 0, 255), width=2)
            draw.text(tuple(picked + 6), str(index), fill=(255, 255, 0, 255), font=font(14), stroke_width=2, stroke_fill=(0, 0, 0, 255))
        big.save(out_dir / f"overlay-{number}.jpg", quality=88)
    print(f"wrote overlays to {out_dir}")


def command_locate(listing_id, number, plane, pixels):
    plan, _ = load(listing_id)
    photo = next(p for p in plan["photos"] if p["file"].startswith(f"{int(number):02d}"))
    camera = camera_from_record(photo["camera"])
    size = photo["size"]
    axis, value = plane.split("=")
    axis, value = "xyz".index(axis), float(value)
    right, up, forward = camera_axes(*camera[3:6])
    focal = (size[1] / 2) / math.tan(camera[6] / 2)
    origin = np.array(camera[:3])
    for text in pixels:
        px, py = (float(v) for v in text.split(","))
        ray = forward + right * (px - size[0] / 2) / focal - up * (py - size[1] / 2) / focal
        if abs(ray[axis]) < 1e-9 or (distance := (value - origin[axis]) / ray[axis]) <= 0:
            print(f"pixel ({px:.0f}, {py:.0f}): the plane {plane} is not in that direction")
            continue
        x, y, z = origin + ray * distance
        print(f"pixel ({px:.0f}, {py:.0f}) on {plane}: x {x:.2f}  y {y:.2f}  z {z:.2f}   ({distance * np.linalg.norm(ray):.2f} m away)")


def main():
    arguments = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(arguments) < 2 or arguments[0] not in ("grid", "solve", "overlay", "locate"):
        print(__doc__)
        raise SystemExit(2)
    command, listing_id, rest = arguments[0], arguments[1], arguments[2:]
    if command == "grid":
        command_grid(listing_id, Path(rest[0]).resolve())
    elif command == "solve":
        command_solve(listing_id, "--write" in sys.argv)
    elif command == "locate":
        command_locate(listing_id, rest[0], rest[1], rest[2:])
    else:
        command_overlay(listing_id, Path(rest[0]).resolve(), set(rest[1:]))


if __name__ == "__main__":
    main()
