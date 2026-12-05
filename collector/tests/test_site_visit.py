"""A visited flat becomes a normal listing: our facts win, unseen ones stay unknown."""

from rent_open_collector import geocode, site_visit


def test_build_one_keeps_the_visit_facts(tmp_path, monkeypatch):
    monkeypatch.setattr(site_visit, "out_dir", lambda source: tmp_path / "listings" / source)
    monkeypatch.setattr(site_visit, "PHOTOS_DIR", tmp_path / "photos")
    monkeypatch.setattr(site_visit, "INSTANCE_DIR", tmp_path)
    monkeypatch.setattr(geocode, "locate", lambda address: {"lat": 25.0718, "lng": 121.6098, "precision": "street"})
    photo_dir = tmp_path / "photos" / "site-visit-example-lane-1-number-2"
    photo_dir.mkdir(parents=True)
    (photo_dir / "01-living-room.jpg").write_bytes(b"jpeg")

    listing = site_visit.build_one({
        "id": "example-lane-1-number-2", "title": "範例巷 1 之 2 號", "address": "內湖區範例路1巷2號",
        "addedAt": "2026-11-14T11:00:00+0800",
        "facts": {"unitKind": "whole-unit", "rooms": 3, "hasBalcony": True, "hasKitchen": True,
                  "bedPlacement": "separate-room", "hasWindowAc": False},
        "photos": [{"file": "01-living-room.jpg", "caption": "客廳"}, {"file": "missing.jpg", "caption": "沒有這張"}],
    })

    assert listing["id"] == "site-visit-example-lane-1-number-2" and listing["source"] == "site-visit"
    assert listing["location"] == {"lat": 25.0718, "lng": 121.6098} and listing["locationSource"] == "nominatim-address"
    assert listing["bedPlacement"] == "separate-room" and listing["hasWindowAc"] is False
    assert listing["url"] is None and listing["rentTwd"] is None
    assert [p["localPath"] for p in listing["photos"]] == ["photos/site-visit-example-lane-1-number-2/01-living-room.jpg"]
    assert listing["photos"][0]["caption"] == "客廳"
    # not seen on the visit: asked about, never failed
    assert {"elevator", "area", "total-monthly-price"} <= set(listing["criteria"]["unknown"])
    assert "separate-bedroom" not in listing["criteria"]["unknown"] + listing["criteria"]["failed"]
    assert (tmp_path / "listings" / "site-visit" / "example-lane-1-number-2.json").exists()
