from conftest import fixture

from feedsapp.parse import SUMMARY_MAX, clean_text, parse_feed, truncate

NOW = 1765400000  # 2025-12-10; fixture dates are later and get clamped below


def test_rss_keeps_only_small_fields():
    body = fixture("rss.xml").replace(b"LONGTEXT", b"word " * 200)
    now = 1797000000  # 2026-12-10
    meta, items = parse_feed(body, now)
    assert meta["title"] == "Example News"
    assert meta["description"] == "Example & news"
    assert len(items) == 2  # the empty item is dropped
    a = items[0]
    assert set(a) == {"title", "link", "summary", "published_at", "dated", "content", "tags"}
    assert a["dated"] and items[1]["dated"]
    assert a["title"] == "City council approves new budget"
    assert a["summary"].startswith("The council voted 7-2 on Tuesday")
    assert len(a["summary"]) <= SUMMARY_MAX
    # the longest publisher text goes to "content" (for the reader view), never the summary
    assert "word word" in a["content"] and "FULL ARTICLE" not in a["summary"]
    short = parse_feed(fixture("rss.xml").replace(b"LONGTEXT", b""), now)[1][0]
    assert "FULL ARTICLE" in short["content"] and "FULL ARTICLE" not in short["summary"]
    assert a["published_at"] == 1796810400  # 2026-12-09 10:00 UTC


def test_future_dates_are_clamped():
    _, items = parse_feed(fixture("rss.xml"), NOW)
    assert all(i["published_at"] <= NOW for i in items)
    assert not any(i["dated"] for i in items)  # clamped = not a real date


def test_atom():
    meta, items = parse_feed(fixture("atom.xml"), 1797000000)
    assert meta["title"] == "Atom Science"
    assert items[0]["link"] == "https://atom.example.org/moon"
    assert items[0]["summary"] == "Researchers report signs of water vapor."
    assert "FULL ATOM" not in repr(items)


def test_json_feed():
    meta, items = parse_feed(fixture("feed.json"), 1797000000)
    assert meta["title"] == "JSON Tech"
    assert len(items) == 1
    assert items[0]["summary"] == "The company said the chip is twice as fast."
    assert "FULL JSON" in items[0]["content"] and "FULL JSON" not in items[0]["summary"]


def test_not_a_feed():
    import pytest
    with pytest.raises(ValueError):
        parse_feed(b"<html><body>nope</body></html>")


def test_truncate_and_clean():
    assert clean_text("<p>A &amp; B</p>\n\n C") == "A & B C"
    t = truncate("x" * 50 + " " + "y" * 400)
    assert len(t) <= 300 and t.endswith("…")
    assert truncate("short") == "short"


def test_other_json_is_not_a_feed():
    import pytest
    for body in (b'{"title": {"rendered": "x"}, "id": 5}', b'[1, 2]', b'{"name": "site manifest"}'):
        with pytest.raises(ValueError):
            parse_feed(body)
    meta, items = parse_feed(b'{"version": "https://jsonfeed.org/version/1.1", "title": 7,'
                             b' "items": [3, {"title": ["x"], "url": "https://a.example/1", "content_text": "Hi"}]}')
    assert meta["title"] == "" and items == []
