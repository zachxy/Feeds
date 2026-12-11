from feedsapp import db
from feedsapp.dedupe import normalize_url, similar_titles, site_of
from feedsapp.fetcher import store_items


def test_normalize_url():
    a = normalize_url("https://WWW.Example.com/story/?utm_source=x&b=2&a=1#top")
    b = normalize_url("http://example.com/story?a=1&b=2&fbclid=zz")
    assert a == b
    assert normalize_url("https://example.com/a/index.html") == normalize_url("https://example.com/a")
    assert normalize_url("https://example.com/?id=1") != normalize_url("https://example.com/?id=2")


def test_site_of():
    assert site_of("https://feeds.bbci.co.uk/news/rss.xml") == "bbci.co.uk"
    assert site_of("https://www.npr.org/x") == "npr.org"
    assert site_of("https://rss.nytimes.com/a") == "nytimes.com"


def test_similar_titles():
    assert similar_titles("Fed raises rates by 0.25%", "Fed Raises Rates by 0.25 %")
    assert similar_titles("Storm hits coast, thousands lose power",
                          "Storm hits coast; thousands lose power")
    assert not similar_titles("Fed raises rates", "Fed holds rates steady")


def _item(title, link, ts=1796810400):
    return {"title": title, "link": link, "summary": "", "published_at": ts}


def test_store_items_dedupes(conn):
    f1, _ = db.upsert_feed(conn, "https://a.com/rss", "A", category="news")
    f2, _ = db.upsert_feed(conn, "https://a.com/world/rss", "A World", category="news")
    f3, _ = db.upsert_feed(conn, "https://b.org/rss", "B", category="news")
    assert store_items(conn, f1, [_item("Mayor wins re-election", "https://a.com/x?utm_medium=rss")]) == 1
    # same URL from another section feed of the same site
    assert store_items(conn, f2, [_item("Mayor wins re-election", "http://www.a.com/x")]) == 0
    # near-identical title from the same site, different URL
    assert store_items(conn, f2, [_item("Mayor wins re-election!", "https://a.com/world/x2")]) == 0
    # same story from an independent site is kept: it's separate coverage
    assert store_items(conn, f3, [_item("Mayor wins re-election", "https://b.org/mayor")]) == 1
    # a duplicate inside a single batch
    batch = [_item("Bridge opens", "https://b.org/bridge"), _item("Bridge opens", "https://b.org/bridge#c")]
    assert store_items(conn, f3, batch) == 1
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 3
