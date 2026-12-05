from rent_open_collector import criteria, jev_photos


def answer(label, probability=0.9):
    """A cached Jev result as classify() stores it (null below the confidence cut)."""
    return {"answers": {"bed_placement": label if probability >= jev_photos.CONFIDENT_PROBABILITY else None}}


def test_bed_placement_labels():
    assert jev_photos.bed_placement(answer("separate_room")) == "separate-room"
    assert jev_photos.bed_placement(answer("loft")) == "loft"
    assert jev_photos.bed_placement(answer("open_space")) == "open-space"
    assert jev_photos.bed_placement(answer("open_space", 0.6)) is None  # not confident: needs review
    assert jev_photos.bed_placement(answer("not_determinable")) is None
    assert jev_photos.bed_placement(None) is None  # no photos or Jev not asked


def test_separate_bedroom_requirement():
    def result(placement):
        evaluated = criteria.evaluate({"bedPlacement": placement})
        name = "separate-bedroom"
        return "fail" if name in evaluated["failed"] else "unknown" if name in evaluated["unknown"] else "ok"

    assert result("separate-room") == "ok"
    assert result("loft") == "ok"  # 樓中樓: the bed is upstairs, out of sight
    assert result("open-space") == "fail"
    assert result(None) == "unknown"


def test_run_reuses_cached_answer_until_photos_change():
    listing = {"photos": [{"localPath": "data/listing-photos/x/00.jpg"}, {"localPath": None}]}
    cached = {**answer("loft"), "inputHash": jev_photos.input_hash(["data/listing-photos/x/00.jpg"])}
    assert jev_photos.run(listing, {"jevPhotos": cached}, client=object()) is cached  # no request made
    assert jev_photos.run({"photos": []}, {"jevPhotos": cached}, client=None) is None


def window_answer(probability: float) -> dict:
    return {"acType": {"window_type": probability, "split_only": 1 - probability, "no_ac_visible": 0.0}}


def test_window_ac_only_when_sure():
    assert jev_photos.has_window_ac(window_answer(0.92)) is True
    assert jev_photos.has_window_ac(window_answer(jev_photos.WINDOW_AC_PROBABILITY)) is True
    assert jev_photos.has_window_ac(window_answer(0.6)) is None  # not sure: stays visible
    assert jev_photos.has_window_ac(window_answer(0.01)) is None  # never asserts "no window unit"
    assert jev_photos.has_window_ac(None) is None


def test_window_ac_fails_criteria_but_never_unknown():
    assert "no-window-ac" in criteria.evaluate({"hasWindowAc": True})["failed"]
    evaluated = criteria.evaluate({"hasWindowAc": None})
    assert "no-window-ac" not in evaluated["failed"] + evaluated["unknown"]


def test_window_ac_cache_has_its_own_version():
    paths = ["data/listing-photos/x/00.jpg"]
    assert jev_photos.input_hash(paths, jev_photos.WINDOW_AC_QUESTION_VERSION) != jev_photos.input_hash(paths)
    listing = {"photos": [{"localPath": paths[0]}]}
    cached = {**window_answer(0.9), "inputHash": jev_photos.input_hash(paths, jev_photos.WINDOW_AC_QUESTION_VERSION)}
    assert jev_photos.run_window_ac(listing, {"jevWindowAc": cached}, client=object()) is cached
