"""Reader view: full text only from licensed sources, rendered as plain HTML."""
import json

from fakes import FakeClient, Resp
from feedsapp import db, items, reader
from feedsapp.fetcher import store_items
from feedsapp.web import create_app

ARTICLE = ("<div><script>alert(1)</script><h2>The vote</h2><p>The council <b>voted 7-2</b> on Tuesday. "
           + "More words follow here. " * 40 + "</p>"
           "<img src='/img/a.jpg' alt='The council'><img src='http://x.example/b.jpg'>"
           "<img src='https://t.example/pixel.gif' width='1' height='1'><img src='javascript:alert(1)'>"
           "<iframe src='https://evil.example'></iframe><blockquote>A quote.</blockquote>"
           "<ul><li>One</li><li>Two</li></ul><p onclick='x()'>Last <a href='https://y.example'>link</a>.</p></div>")


def test_html_to_blocks_is_plain_and_safe():
    blocks = reader.html_to_blocks(ARTICLE, "https://news.example/story")
    kinds = [b["t"] for b in blocks]
    assert kinds[:2] == ["h", "p"] and "q" in kinds and kinds.count("li") == 2
    imgs = [b for b in blocks if b["t"] == "img"]
    assert imgs == [{"t": "img", "src": "https://news.example/img/a.jpg", "alt": "The council"}]
    text = json.dumps(blocks)
    assert "alert" not in text and "<" not in text and "evil" not in text and "onclick" not in text
    assert blocks[-1] == {"t": "p", "x": "Last link."}


def test_limits():
    blocks = reader.html_to_blocks("<p>" + "x " * 80_000 + "</p><p>more</p>" * 10)
    assert reader.text_length(blocks) < reader.MAX_CHARS + 1000
    assert "cut here" in blocks[-1]["x"]


def feed_item(conn, content):
    f = db.upsert_feed(conn, "https://news.example/rss", "News Daily", "https://news.example/", category="news")[0]
    store_items(conn, f, [{"title": "Council passes budget", "link": "https://news.example/a",
                           "summary": "Short.", "published_at": db.now() - 60, "content": content}])
    conn.commit()
    return conn.execute("SELECT id FROM items").fetchone()[0]


def client(db_path, fake=None):
    app = create_app(db_path)
    app.testing = True
    app.config["READER_CLIENT"] = fake or FakeClient([])
    return app.test_client()


def test_feed_full_text_shown_in_app(db_path, conn):
    iid = feed_item(conn, ARTICLE)
    c = client(db_path)
    home = c.get("/").get_data(as_text=True)
    assert f'href="/i/{iid}">Council passes budget' in home and 'href="https://news.example/a"' in home
    r = c.get(f"/i/{iid}")
    html = r.get_data(as_text=True)
    assert "voted 7-2 on Tuesday" in html and "<b>" not in html.split('class="art"')[1].split("</div>")[0]
    assert '<img src="https://news.example/img/a.jpg"' in html and 'referrerpolicy="no-referrer"' in html
    assert "own feed. © the publisher" in html
    assert 'href="https://news.example/a"' in html                 # link to the original
    assert "img-src https:" in r.headers["Content-Security-Policy"]
    assert "img-src" not in c.get("/").headers["Content-Security-Policy"]
    assert "<script" not in html and len(html.encode()) < 200_000


def test_teaser_is_not_kept(db_path, conn):
    iid = feed_item(conn, "<p>Just a teaser.</p>")
    assert reader.load(conn, iid) is None
    html = client(db_path).get(f"/i/{iid}").get_data(as_text=True)
    assert "Short." in html and "only gives this summary" in html


def test_satire_banner(db_path, conn):
    f = db.upsert_feed(conn, "https://joke.example/rss", "Joke Times", category="satire")[0]
    store_items(conn, f, [{"title": "Man declares war on Mondays", "link": "https://joke.example/1",
                           "summary": "", "published_at": db.now(), "content": ""}])
    conn.commit()
    iid = conn.execute("SELECT id FROM items").fetchone()[0]
    html = client(db_path).get(f"/i/{iid}").get_data(as_text=True)
    assert "[satire] This is a joke" in html


WIKI_JSON = {"query": {"pages": [{"title": "Apollo 11", "pageimage": "Aldrin Apollo 11.jpg",
                                  "original": {"source": "https://upload.wikimedia.org/a/Aldrin.jpg"},
                                  "extract": "Apollo 11 was the first crewed landing.\n\n== Mission ==\nIt launched in July.\n"
                                             "== References ==\nShould not appear."}]}}


def test_wikipedia_event_fetched_once_and_credited(db_path, conn):
    items.add(conn, source="wikipedia", kind="event", category="science", title="Apollo 11 lands on the Moon",
              year=1969, month=7, day=20, precision="day", link="https://en.wikipedia.org/wiki/Apollo_11",
              uniq_key="wp:1")
    conn.commit()
    iid = conn.execute("SELECT id FROM items").fetchone()[0]
    fake = FakeClient([("en.wikipedia.org/w/api.php", Resp(200, json.dumps(WIKI_JSON)))])
    c = client(db_path, fake)
    html = c.get(f"/i/{iid}").get_data(as_text=True)
    assert "first crewed landing" in html and "<h2>Mission</h2>" in html and "Should not appear" not in html
    assert "Creative Commons Attribution-ShareAlike" in html and "File:Aldrin_Apollo_11.jpg" in html
    assert 'src="https://upload.wikimedia.org/a/Aldrin.jpg"' in html
    c.get(f"/i/{iid}")
    assert len(fake.calls) == 1 and "titles=Apollo%2011" in fake.calls[0]


def test_failed_fetch_falls_back_and_is_remembered(db_path, conn):
    items.add(conn, source="wikidata", kind="event", category="other", title="Battle of Marathon fought",
              year=-489, precision="year", link="https://en.wikipedia.org/wiki/Battle_of_Marathon", uniq_key="wd:1")
    conn.commit()
    iid = conn.execute("SELECT id FROM items").fetchone()[0]
    fake = FakeClient([("api.php", Resp(503))])
    c = client(db_path, fake)
    html = c.get(f"/i/{iid}").get_data(as_text=True)
    assert "Battle of Marathon fought" in html and "couldn't be loaded from Wikipedia" in html
    c.get(f"/i/{iid}")
    assert len(fake.calls) == 1                     # not retried for a week


def test_chronam_ocr(db_path, conn):
    link = "https://chroniclingamerica.loc.gov/lccn/sn83030213/1865-03-05/ed-1/seq-1/"
    items.add(conn, source="chronam", kind="archive", category="news", title="New-York tribune, Mar 5, 1865, page 1",
              year=1865, month=3, day=5, precision="day", link=link, uniq_key="chronam:" + link)
    conn.commit()
    iid = conn.execute("SELECT id FROM items").fetchone()[0]
    ocr = "THE INAUGURATION\nThe President took the oath of of-\nfice yesterday.\n\nSecond paragraph here."
    fake = FakeClient([("seq-1/ocr.txt", Resp(200, ocr))])
    html = client(db_path, fake).get(f"/i/{iid}").get_data(as_text=True)
    assert "oath of office yesterday" in html and "Second paragraph here." in html
    assert "Public domain" in html and fake.calls == [link + "ocr.txt"]


def test_gdelt_headline_never_fetched(db_path, conn):
    items.add(conn, source="gdelt", kind="headline", category="news", title="Some outlet's headline here",
              year=2020, month=1, day=1, precision="day", link="https://outlet.example/x")
    conn.commit()
    iid = conn.execute("SELECT id FROM items").fetchone()[0]
    fake = FakeClient([])
    html = client(db_path, fake).get(f"/i/{iid}").get_data(as_text=True)
    assert fake.calls == [] and "outlet.example/x" in html and "Only the headline and link" in html
