"""Word search, the source filter, active-filter links and date suggestions."""
import re

from feedsapp import browse, db, items, search
from feedsapp.fetcher import store_items
from feedsapp.web import create_app


def test_query_syntax():
    assert search.fts5_query("rail strike") == '"rail" AND "strike"'
    assert search.fts5_query('"rail strike" -bus') == '"rail strike" NOT "bus"'
    assert search.fts5_query("rail or bus") == '("rail" OR "bus")'
    assert search.fts5_query("-only") is None and not search.has_terms("-only")
    assert search.fts5_query('a"b) AND (') == '"a" AND "b" AND "and"'    # punctuation can't break it


def test_date_suggestions():
    assert browse.suggest_date("1,865") == "1865"
    assert browse.suggest_date("186 5") == "1865"
    assert browse.suggest_date("60s") == "1960s"
    assert browse.suggest_date("44 b.c.") == "44 bce"
    assert browse.suggest_date("zzz") is None


def seed(conn):
    news = db.upsert_feed(conn, "https://n.example/rss", "News Co", category="news")[0]
    other = db.upsert_feed(conn, "https://o.example/rss", "Other Paper", category="news")[0]
    now = db.now()
    store_items(conn, news, [
        {"title": "Rail workers strike over pay", "link": "https://n.example/1", "summary": "", "published_at": now - 60},
        {"title": "Bus fares frozen", "link": "https://n.example/2", "summary": "The rail operator was not affected.", "published_at": now - 120},
        {"title": "Budget passes", "link": "https://n.example/3", "summary": "", "published_at": now - 180}])
    store_items(conn, other, [
        {"title": "Strikes planned on the railways", "link": "https://o.example/1", "summary": "", "published_at": now - 240}])
    items.add(conn, source="wikipedia", kind="event", category="other", title="First public railway opens",
              year=1825, precision="day", month=9, day=27, uniq_key="t:rail", link="https://en.wikipedia.org/x")
    conn.commit()


def titles(html):
    return re.findall(r'<li><span class="w">.*?</span><div>(?:<span class="sat">satire</span>)?<a class="h" href="/i/\d+[^"]*"[^>]*>([^<]+)</a>', html)


def test_search_pages(db_path, conn):
    seed(conn)
    app = create_app(db_path)
    c = app.test_client()
    page = c.get("/?q=strike").get_data(as_text=True)
    assert set(titles(page)) == {"Rail workers strike over pay", "Strikes planned on the railways"}   # stemming
    assert "“strike”" in page and "2 items" in page and "best match" in page
    assert titles(c.get('/?q="rail workers"').get_data(as_text=True)) == ["Rail workers strike over pay"]
    assert "Bus fares frozen" in titles(c.get("/?q=rail -strike").get_data(as_text=True))
    assert "Rail workers strike over pay" not in titles(c.get("/?q=rail -strike").get_data(as_text=True))
    assert len(titles(c.get("/?q=bus or budget").get_data(as_text=True))) == 2
    # Search reaches history too, combined with dates.
    assert titles(c.get("/?q=railway&from=1800&to=1900").get_data(as_text=True)) == ["First public railway opens"]
    # Source filter, alone and with search.
    assert set(titles(c.get("/?src=other").get_data(as_text=True))) == {"Strikes planned on the railways"}
    assert titles(c.get("/?q=strike&src=news+co").get_data(as_text=True)) == ["Rail workers strike over pay"]
    # Each active filter has a link that removes just it.
    page = c.get("/?q=strike&src=other&sort=old").get_data(as_text=True)
    assert 'aria-label="remove “strike”"' in page and "clear all" in page
    assert 'href="?src=other&amp;sort=old" aria-label="remove “strike”"' in page
    # Nonsense and empty searches don't crash.
    for q in ["-", '"', "()", "*", "the"]:
        assert c.get("/", query_string={"q": q}).status_code == 200


def test_bad_date_offers_a_fix(db_path, conn):
    c = create_app(db_path).test_client()
    page = c.get("/?from=186+5").get_data(as_text=True)
    assert "Did you mean from" in page and 'from=1865' in page


def test_search_index_follows_edits(conn):
    """The SQLite index is kept in step with inserts, edits and deletes."""
    if conn.dialect != "sqlite":
        return
    seed(conn)
    hit = lambda q: conn.execute("SELECT count(*) FROM items_fts WHERE items_fts MATCH ?", (q,)).fetchone()[0]
    assert hit('"budget"') == 1
    conn.execute("UPDATE items SET title = 'Spending plan passes' WHERE title = 'Budget passes'")
    assert hit('"budget"') == 0 and hit('"spending"') == 1
    conn.execute("DELETE FROM items WHERE title = 'Spending plan passes'")
    assert hit('"spending"') == 0


def test_menu_counts_follow_the_filters(db_path, conn):
    seed(conn)
    browse._facet_cache.clear()
    c = create_app(db_path).test_client()
    page = c.get("/?q=strike").get_data(as_text=True)
    # Two news headlines match "strike": the category row and kind menu say so,
    # and choices with nothing (the history event, other categories) drop out.
    assert re.search(r'news</a> <span class="m">2</span>', page)
    assert "news headlines (2)" in page and "history events" not in page
    assert "satire</a>" not in page.split("categories:")[1].split("</div>")[0]
    # A menu doesn't count against its own choice: with cat=news picked, the
    # other categories still show what picking them would give.
    page = c.get("/?q=railway&cat=news&to=all+time").get_data(as_text=True)
    row = page.split("categories:")[1].split("</div>")[0]
    assert re.search(r'<b>news</b> <span class="m">1</span>', row)
    assert re.search(r'other</a> <span class="m">1</span>', row)      # the 1825 railway event
    assert "everything (1)" in page and "history events" not in page   # kinds within news only
