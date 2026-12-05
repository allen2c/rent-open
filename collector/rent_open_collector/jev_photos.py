"""Jev decisions on listing photos: is the bed out of sight from the front door,
and is there a window-type air conditioner?

Separate bedroom (criteria.requireSeparateBedroom): at least one bedroom and one living room, and the bed
must not be visible from the front door. A floor-to-ceiling wall or
floor-to-ceiling sliding door counts as a separation; a curtain, glass
partition, lattice, shelves or half wall does not. A bed on a loft
(mezzanine) level counts as out of sight. Conservative: below
CONFIDENT_PROBABILITY the answer is null (needs review).

Window-type AC (criteria.rejectWindowAirConditioner): only split or ceiling-concealed units are
accepted; a listing is dropped only when Jev is sure it sees a window unit.

How the wording and thresholds were chosen: docs/jev.md
"""

from __future__ import annotations

import hashlib

from jev_lite import Choice, Image, Noul, TypeSafe
from PIL import Image as PillowImage
from PIL import ImageOps

from .common import INSTANCE_DIR

CONFIDENT_PROBABILITY = 0.8
MAX_PHOTOS = 16
MAX_SIDE_PX = 672
MIN_SIDE_PX = 280  # Jev accepts each side from 280 to 1568 px
JEV_MAX_SIDE_PX = 1568
QUESTION_VERSION = "bed-placement-v1"
WINDOW_AC_QUESTION_VERSION = "window-ac-v1"
# every listing at >= 0.6 had a window unit (54/54 checked by hand); 0.7 leaves room for run-to-run drift
WINDOW_AC_PROBABILITY = 0.7

BED_PLACEMENT = Choice(
    instructions=(
        "The `photo_N` fields are all the photos of one rental flat. Think about the flat's floor plan. "
        "Where is the bed (or the sleeping area, if no bed is shown) relative to the front door and living area?"
    ),
    criteria={
        "separate_room": "The bed is in its own bedroom, separated from the front door and living area by walls"
                         " or a sliding door that run from floor to ceiling",
        "open_space": "The bed is in the same open space as the front door, sofa or kitchen, or is separated only by"
                      " a curtain, glass, a lattice screen, shelves or a half wall",
        "loft": "The bed is on a mezzanine or loft level reached by stairs or a ladder above the main room",
        "not_determinable": "The photos do not show enough to tell",
    },
)

# Asked together with one yes/no question per photo, exactly as in the experiment
# (the thresholds were measured on this request shape).
AC_TYPE = Choice(
    instructions=(
        "The `photo_N` fields are all the photos of one rental flat in Taiwan. Look for air conditioners. "
        "A window-type air conditioner is one boxy unit set into a window frame or a hole in the wall, its whole "
        "front grille facing the room (often with boards or panels filling the gap around it). A split air "
        "conditioner is a long flat indoor unit mounted high on a wall, or a ceiling-concealed unit with only "
        "vents visible; its compressor is outside. Which air conditioners does the flat have?"
    ),
    criteria={
        "window_type": "At least one window-type air conditioner is clearly visible",
        "split_only": "Air conditioners are visible and every one of them is a split (wall-mounted or ceiling) unit",
        "no_ac_visible": "No air conditioner can be seen, or it is too small or blurry to tell its type",
    },
)


def window_photo_question(k: int) -> Noul:
    return Noul(
        instructions=f"Look only at `photo_{k}`.",
        criteria={
            "true": "The photo clearly shows a window-type air conditioner: one boxy unit set into a window or wall opening",
            "false": "The photo shows no window-type air conditioner",
        },
    )


PLACEMENT_LABELS = {"separate_room": "separate-room", "open_space": "open-space", "loft": "loft"}


def usable_photos(listing: dict) -> list[str]:
    return [p["localPath"] for p in listing.get("photos") or [] if p.get("localPath")][:MAX_PHOTOS]


def input_hash(paths: list[str], version: str = QUESTION_VERSION) -> str:
    return hashlib.sha256("|".join([version, *paths]).encode()).hexdigest()[:16]


def _prepare(path: str) -> Image | None:
    try:
        picture = ImageOps.exif_transpose(PillowImage.open(INSTANCE_DIR / path)).convert("RGB")
    except (OSError, ValueError):
        return None
    picture.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX))
    if min(picture.size) < MIN_SIDE_PX:
        scale = MIN_SIDE_PX / min(picture.size)
        picture = picture.resize((round(picture.width * scale), round(picture.height * scale)))
        if max(picture.size) > JEV_MAX_SIDE_PX:  # a very thin strip: not worth sending
            return None
    return Image.from_pil(picture, format="jpeg")


def classify(client: TypeSafe, paths: list[str]) -> dict | None:
    """Returns {"answers": {"bed_placement": label|None}, "probabilities", "photoCount", "requestId", "model"}."""
    images = [image for image in map(_prepare, paths) if image is not None]
    if not images:
        return None
    response = client.system_one.create(
        state={f"photo_{k}": image for k, image in enumerate(images)},
        questions={"bed_placement": BED_PLACEMENT},
    )
    answer = response.choices["bed_placement"]
    top = answer.choice
    return {
        "answers": {"bed_placement": top if answer.probabilities[top] >= CONFIDENT_PROBABILITY else None},
        "probabilities": {"bed_placement": {k: round(v, 4) for k, v in answer.probabilities.items()}},
        "photoCount": len(images),
        "requestId": response.request_id,
        "model": response.model,
    }


def run(listing: dict, previous: dict, client) -> dict | None:
    """Reuse the previous answer unless the downloaded photos changed."""
    paths = usable_photos(listing)
    if not paths:
        return None
    jev, wanted = previous.get("jevPhotos"), input_hash(paths)
    if client and (not jev or jev.get("inputHash") != wanted):
        jev = classify(client, paths)
        if jev:
            jev["inputHash"] = wanted
    return jev


def bed_placement(jev: dict | None) -> str | None:
    """separate-room / loft / open-space, or None when Jev was not confident or not asked."""
    label = ((jev or {}).get("answers") or {}).get("bed_placement")
    return PLACEMENT_LABELS.get(label) if label else None


def classify_window_ac(client: TypeSafe, paths: list[str]) -> dict | None:
    """Returns {"acType": probabilities, "photos": [{"path", "window"}], "requestId", "model"}."""
    pairs = [(path, image) for path in paths if (image := _prepare(path)) is not None]
    if not pairs:
        return None
    response = client.system_one.create(
        state={f"photo_{k}": image for k, (_, image) in enumerate(pairs)},
        questions={"ac_type": AC_TYPE, **{f"window_{k}": window_photo_question(k) for k in range(len(pairs))}},
    )
    answers = response.answers
    return {
        "acType": {k: round(v, 4) for k, v in answers["ac_type"].probabilities.items()},
        "photos": [{"path": path, "window": round(answers[f"window_{k}"].noul, 4)} for k, (path, _) in enumerate(pairs)],
        "requestId": response.request_id,
        "model": response.model,
    }


def run_window_ac(listing: dict, previous: dict, client) -> dict | None:
    """Reuse the previous answer unless the downloaded photos changed."""
    paths = usable_photos(listing)
    if not paths:
        return None
    jev, wanted = previous.get("jevWindowAc"), input_hash(paths, WINDOW_AC_QUESTION_VERSION)
    if client and (not jev or jev.get("inputHash") != wanted):
        jev = classify_window_ac(client, paths)
        if jev:
            jev["inputHash"] = wanted
    return jev


def has_window_ac(jev: dict | None) -> bool | None:
    """True only when Jev is sure; otherwise None (a missed window unit stays visible, never a false drop)."""
    probability = ((jev or {}).get("acType") or {}).get("window_type")
    return True if probability is not None and probability >= WINDOW_AC_PROBABILITY else None
