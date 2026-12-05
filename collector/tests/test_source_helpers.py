from datetime import date, timedelta

from rent_open_collector.sources import source_helpers
from rent_open_collector.sources.source_helpers import UnavailableListings, html_text


def test_unavailable_listings_skip_until_entry_changes_or_retry_age(tmp_path, monkeypatch):
    monkeypatch.setattr(source_helpers, "DATA", tmp_path)
    item = {"id": "1", "price": 20000}
    unavailable = UnavailableListings("example")
    assert not unavailable.skip("1", item)
    unavailable.mark("1", item)
    assert "1" in unavailable and (tmp_path / "cache" / "example-unavailable.json").exists()
    reloaded = UnavailableListings("example")
    assert reloaded.skip("1", item)
    assert not reloaded.skip("1", {**item, "price": 19000})
    assert not reloaded.skip("1", item, today=date.today() + timedelta(days=8))
    reloaded.clear("1")
    assert "1" not in UnavailableListings("example")


def test_html_text_keeps_or_collapses_line_breaks():
    fragment = "<p>a&nbsp; b<br>c <!-- note --></p>\n d"
    assert html_text(fragment) == "a b\nc\nd"
    assert html_text(fragment, keep_lines=False) == "a b c d"
    assert html_text(None) == ""
