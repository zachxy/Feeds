import re
import json

from feedsapp import db
from feedsapp.fetcher import store_items
from feedsapp.web import create_app


def make(db_path, conn):
    n = db.upsert_feed(conn, "https://news.example/rss", "News Daily", "https://news.example/", category="news")[0]
    s = db.upsert_feed(conn, "https://onion.example/rss", "Joke Times", category="satire")[0]
    now = db.now()
    store_items(conn, n, [{"title": "Real headline", "link": "https://news.example/a", "summary": "", "published_at": now - 120}])
    store_items(conn, s, [{"title": "Fake headline", "link": "https://onion.example/a", "summary": "", "published_at": now - 60}])
    conn.commit()
    app = create_app(db_path)
    app.testing = True
    return app.test_client()


def test_home_labels_satire(db_path, conn):
    c = make(db_path, conn)
    html = c.get("/").get_data(as_text=True)
    assert "Real headline" in html and "Fake headline" in html
    line = [l for l in html.splitlines() if "Fake headline" in l][0]
    assert '<span class="sat">satire</span>' in line
    assert "<script" not in html and "<img" not in html
    assert len(html.encode()) < 200_000


def test_category_page(db_path, conn):
    c = make(db_path, conn)
    html = c.get("/c/news").get_data(as_text=True)
    assert "Real headline" in html and "Fake headline" not in html
    sat = c.get("/c/satire").get_data(as_text=True)
    assert "Fake headline" in sat and '<span class="sat">satire</span>' in sat
    assert c.get("/c/bogus").status_code == 404


def test_pagination(db_path, conn):
    f = db.upsert_feed(conn, "https://many.example/rss", "Many", category="tech")[0]
    now = db.now()
    store_items(conn, f, [{"title": " ".join(w * (i % 5 + 1) for w in (f"{i:03d}", chr(97 + i % 26), chr(97 + i // 26))), "link": f"https://many.example/{i}",
                           "summary": "", "published_at": now - i * 60} for i in range(100)])
    c = make(db_path, conn)
    p1 = c.get("/").get_data(as_text=True)
    assert 'href="?page=2">next' in p1
    p2 = c.get("/?page=2").get_data(as_text=True)
    assert ">next<" not in p2 and ">prev<" in p2


def test_feeds_table_sorting(db_path, conn):
    c = make(db_path, conn)
    asc = c.get("/feeds?sort=name").get_data(as_text=True)
    assert asc.index("Joke Times") < asc.index("News Daily")
    desc = c.get("/feeds?sort=name&dir=desc").get_data(as_text=True)
    assert desc.index("News Daily") < desc.index("Joke Times")
    assert c.get("/feeds?sort=1;drop").status_code == 200  # unknown sort ignored


def test_feed_detail(db_path, conn):
    c = make(db_path, conn)
    assert "Real headline" in c.get("/f/1").get_data(as_text=True)
    assert c.get("/f/999").status_code == 404


def test_submit(db_path, conn):
    c = make(db_path, conn)
    assert c.post("/submit", data={"url": "https://new.example/feed"}).status_code == 400   # no CSRF token
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/submit").get_data(as_text=True)).group(1)
    r = c.post("/submit", data={"csrf": tok, "url": "https://new.example/feed", "note": "hi"})
    assert "review queue" in r.get_data(as_text=True)
    c.post("/submit", data={"csrf": tok, "url": "https://new.example/feed"})
    assert conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 1
    assert "full http" in c.post("/submit", data={"csrf": tok, "url": "javascript:alert(1)"}).get_data(as_text=True)


def test_quiz_flow(db_path, conn):
    c = make(db_path, conn)
    assert "No quiz yet" in c.get("/quiz").get_data(as_text=True)
    qid = conn.execute("INSERT INTO quizzes (quiz_date, created_at) VALUES ('2026-12-10', 0) RETURNING id").fetchone()[0]
    for pos in range(2):
        conn.execute("INSERT INTO questions (quiz_id, position, question, options_json, answer_index, explanation, sources_json)"
                     " VALUES (?,?,?,?,?,?,?)", (qid, pos, f"Question {pos}?", json.dumps(["A", "B", "C", "D"]), 1,
                                                 "Because the sources say so.", json.dumps([{"title": "t", "link": "https://news.example/a", "source": "News Daily"}])))
    conn.commit()
    html = c.get("/quiz").get_data(as_text=True)
    assert 'type="radio"' in html and "2026-12-10" in html
    ids = [r[0] for r in conn.execute("SELECT id FROM questions ORDER BY position")]
    r = c.post("/quiz/2026-12-10", data={f"q{ids[0]}": "1", f"q{ids[1]}": "3"}).get_data(as_text=True)
    assert "Score: 1 / 2" in r and "right" in r and "wrong" in r
    assert "Because the sources say so." in r and "https://news.example/a" in r
    assert c.get("/quiz/2020-01-01").status_code == 404


def test_topics_and_hidden_sources(db_path, conn):
    from feedsapp import topics
    a = db.upsert_feed(conn, "https://pol.example/politics/rss", "Pol Daily - Politics", category="news")[0]
    b = db.upsert_feed(conn, "https://style.example/rss", "Style Mag", category="other")[0]
    now = db.now()
    store_items(conn, a, [{"title": "Budget vote set for Tuesday", "link": "https://pol.example/x/1",
                           "summary": "", "published_at": now - 60}])
    store_items(conn, b, [{"title": "Winter coats to buy", "link": "https://style.example/fashion/coats",
                           "summary": "", "published_at": now - 120, "tags": ["Fashion"]},
                          {"title": "Paris runway designer couture show", "link": "https://style.example/a",
                           "summary": "", "published_at": now - 180}])
    got = dict(conn.execute("SELECT title, topic FROM items").fetchall())
    assert got["Budget vote set for Tuesday"] == "politics"          # section feed
    assert got["Winter coats to buy"] == "fashion"                   # publisher's tag
    assert got["Paris runway designer couture show"] == "fashion"    # headline words
    c = make(db_path, conn)
    page = c.get("/?topic=fashion").get_data(as_text=True)
    assert "Winter coats" in page and "Budget vote" not in page
    assert "fashion &amp; beauty" in page                            # topic menu
    # hide a source: a confirm page, then a POST
    assert "hide it" in c.get(f"/source/{b}?action=hide&next=/").get_data(as_text=True)
    import re
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/settings").get_data(as_text=True)).group(1)
    r = c.post(f"/source/{b}", data={"action": "hide", "next": "/", "csrf": tok})
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    home = c.get("/").get_data(as_text=True)
    assert "Winter coats" not in home and "Budget vote" in home and "1 source hidden" in home
    assert "Winter coats" in c.get(f"/f/{b}").get_data(as_text=True)    # its own page still shows it
    # my feed by topic; settings lists the hidden source
    c.post("/settings", data={"topics_form": "1", "topic": ["politics", "nope"], "csrf": tok})
    my = c.get("/my").get_data(as_text=True)
    assert "Budget vote" in my and "topics: politics" in my
    s = c.get("/settings?q=style").get_data(as_text=True)
    assert "Style Mag" in s and 'name="hide" value="%d" checked' % b in s
    c.post(f"/source/{b}", data={"action": "unhide", "csrf": tok})
    assert "Winter coats" in c.get("/").get_data(as_text=True)
    assert topics.valid("politics") and not topics.valid("nope")
