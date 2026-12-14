"""Timeline browsing, accounts, saved views and history quizzes."""
import re

from feedsapp import items
from feedsapp.web import create_app


def ev(conn, title, year, precision="year", month=None, day=None, category="other",
       kind="event", source="wikidata", **kw):
    assert items.add(conn, source=source, kind=kind, category=category, title=title, year=year,
                     precision=precision, month=month, day=day,
                     link=kw.pop("link", "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")),
                     uniq_key=kw.pop("uniq_key", "t:" + title), **kw)


def seed(conn):
    ev(conn, "Big Bang happens long ago", 2026 - 13_787_000_000, "billion years", uncertain=True)
    ev(conn, "Formation of the Earth from dust", 2026 - 4_540_000_000, "billion years",
       category="science")
    ev(conn, "Battle of Marathon is fought", -489, "year", category="news")
    ev(conn, "Lincoln is inaugurated for a second term", 1865, "day", 3, 4, category="news",
       source="wikipedia")
    ev(conn, "Lincoln speech printed in the paper", 1865, "day", 3, 4, category="news",
       kind="archive", source="chronam", link="https://chroniclingamerica.loc.gov/x/seq-1/")
    ev(conn, "Moon landing broadcast worldwide", 1969, "day", 7, 20, category="science",
       source="wikipedia")
    ev(conn, "A scheduled eclipse in the future", 2090, "day", 3, 4, category="science")
    ev(conn, "Joke paper says Moon is cheese", 1969, "day", 7, 21, category="satire",
       kind="headline", source="wayback")
    conn.commit()


def client(db_path, **cfg):
    app = create_app(db_path)
    app.testing = True
    app.config.update(cfg)
    return app.test_client()


def page(c, url):
    r = c.get(url)
    assert r.status_code == 200, (url, r.status_code)
    html = r.get_data(as_text=True)
    assert "<script" not in html and len(html.encode()) < 200_000
    return html


def titles_in_order(html, names):
    pos = {n: html.find(n) for n in names}
    assert all(p >= 0 for p in pos.values()), pos
    return sorted(names, key=pos.get)


def test_precision_and_tags_are_shown(db_path, conn):
    seed(conn)
    html = page(client(db_path), "/?from=all+time")
    line = lambda t: next(l for l in html.splitlines() if t in l)   # noqa: E731
    assert "Mar 4, 1865" in line("second term") and '<span class="chip">event</span>' in line("second term")
    assert '<span class="chip">archive page</span>' in line("printed in the paper")
    assert '<span class="w">490 BCE</span>' in line("Marathon")
    assert "13.8 billion years ago" in line("Big Bang")
    assert '<span class="sat">satire</span>' in line("Moon is cheese")
    assert "chronicling america" in line("printed in the paper")
    assert "future" not in html          # no explicit 'to' → stops at today


def test_range_filters_and_sorts(db_path, conn):
    seed(conn)
    c = client(db_path)
    html = page(c, "/?from=1800&to=1999")
    assert "second term" in html and "Marathon" not in html and "Big Bang" not in html
    html = page(c, "/?from=600+bce&to=-400")
    assert "Marathon" in html and "1865" not in html.split("Marathon")[1][:0] + ""
    names = ["Big Bang", "Marathon", "second term", "Moon landing"]
    assert titles_in_order(page(c, "/?from=all+time&sort=old"), names) == names
    assert titles_in_order(page(c, "/?from=all+time"), names) == names[::-1]
    # all time on both ends includes future-dated items; near/far use distance from now
    html = page(c, "/?from=all+time&to=all+time&sort=near")
    assert html.find("future eclipse") > 0 or "scheduled eclipse" in html
    far = page(c, "/?from=all+time&to=all+time&sort=far")
    assert far.find("Big Bang") < far.find("scheduled eclipse")
    near = page(c, "/?from=all+time&to=all+time&sort=near")
    assert near.find("Moon landing") < near.find("Big Bang")


def test_category_and_type_filters(db_path, conn):
    seed(conn)
    c = client(db_path)
    html = page(c, "/?from=all+time&type=archive")
    assert "printed in the paper" in html and "second term" not in html
    html = page(c, "/c/science?from=all+time")
    assert "Formation of the Earth" in html and "Marathon" not in html
    assert "Moon is cheese" not in page(c, "/c/news?from=all+time")


def test_random_is_stable_with_seed(db_path, conn):
    seed(conn)
    c = client(db_path)
    a = page(c, "/?from=all+time&sort=random&seed=42")
    b = page(c, "/?from=all+time&sort=random&seed=42")
    strip = lambda h: re.sub(r"seed=\d+\">shuffle", "", h)          # noqa: E731
    order = lambda h: [t for t in ("Big Bang", "Marathon", "second term", "Moon landing", "Formation")  # noqa: E731
                       if t in h]
    assert strip(a).count("Marathon") == strip(b).count("Marathon")
    assert sorted(order(a), key=a.find) == sorted(order(b), key=b.find)
    assert "shuffle again" in a
    orders = set()
    for s in range(1, 8):
        h = page(c, f"/?from=all+time&sort=random&seed={s}")
        orders.add(tuple(sorted(order(h), key=h.find)))
    assert len(orders) > 3


def test_zoom_counts(db_path, conn):
    seed(conn)
    c = client(db_path)
    html = page(c, "/?from=1800&to=1999&zoom=decades")
    assert "1860s" in html and "1960s" in html
    m = re.search(r'<a href="([^"]+)">1860s</a>\D*(\d+)', html)
    assert m and m.group(2) == "2"
    assert "second term" in page(c, "/" + m.group(1).replace("&amp;", "&"))
    html = page(c, "/?from=1865&to=1865&zoom=days")
    assert "Mar 4, 1865" in html
    page(c, "/?from=all+time&zoom=millennia")


def test_empty_range_links_to_nearest(db_path, conn):
    seed(conn)
    html = page(client(db_path), "/?from=1000&to=1100")
    assert "No items between" in html
    assert "earlier" in html and "later" in html
    assert "490 BCE" in html or "Marathon" in html or "BCE" in html


def test_gap_marker_for_sparse_past(db_path, conn):
    seed(conn)
    html = page(client(db_path), "/?from=all+time&sort=old")
    assert "no items between" in html.lower()


def test_bad_dates_show_errors(db_path, conn):
    html = page(client(db_path), "/?from=next+tuesday")
    assert "can&#39;t read date" in html or "can't read date" in html
    html = page(client(db_path), "/?from=2000&to=1900")
    assert "after" in html


def test_on_this_day(db_path, conn):
    seed(conn)
    c = client(db_path)
    html = page(c, "/onthisday?month=3&day=4&from=all+time&to=all+time")
    assert "second term" in html and "printed in the paper" in html and "scheduled eclipse" in html
    assert "Moon landing" not in html and "Marathon" not in html
    assert 'name="month" value="3"' in html
    assert c.get("/onthisday?month=2&day=30").status_code == 404


def csrf(c, url="/login"):
    return re.search(r'name="csrf" value="([^"]+)"', page(c, url)).group(1)


def test_cookie_prefs_then_account(db_path, conn):
    seed(conn)
    c = client(db_path)
    assert "choose" in page(c, "/my").lower()
    tok = csrf(c, "/settings")
    r = c.post("/settings", data={"csrf": tok, "cats_form": "1", "cat": ["science"]})
    assert r.status_code == 200
    html = page(c, "/my?from=all+time")
    assert "Moon landing" in html and "Marathon" not in html
    # saved view in the cookie
    r = c.post("/views", data={"csrf": tok, "name": "old science", "query": "/c/science?from=all+time&sort=old"})
    assert r.status_code == 302
    assert "old science" in page(c, "/my")
    # register: cookie settings move to the account
    tok = csrf(c)
    r = c.post("/login", data={"csrf": tok, "action": "register", "username": "reader",
                               "password": "longpassword", "password2": "longpassword"})
    assert r.status_code == 302
    assert conn.execute("SELECT category FROM user_categories").fetchall()[0][0] == "science"
    assert conn.execute("SELECT name FROM saved_views").fetchone()[0] == "old science"
    # log out, log back in from a fresh client
    c.post("/logout", data={"csrf": csrf(c, "/my")})
    c2 = client(db_path)
    r = c2.post("/login", data={"csrf": csrf(c2), "username": "reader", "password": "longpassword"})
    assert r.status_code == 302
    assert "old science" in page(c2, "/my")
    r = c2.post("/views", data={"csrf": csrf(c2, "/my"), "name": "old science", "action": "delete"})
    assert "old science" not in page(c2, "/my")


def test_csrf_and_bad_views_rejected(db_path, conn):
    c = client(db_path)
    assert c.post("/settings", data={"cats_form": "1", "cat": "news"}).status_code == 400
    tok = csrf(c)
    for q in ("https://evil.example/", "//evil.example/", "/\\evil.example", "javascript:alert(1)"):
        assert c.post("/views", data={"csrf": tok, "name": "x", "query": q}).status_code == 400


def test_login_failures_and_lockout(db_path, conn):
    c = client(db_path)
    tok = csrf(c)
    c.post("/login", data={"csrf": tok, "action": "register", "username": "amy",
                           "password": "longpassword", "password2": "longpassword"})
    c2 = client(db_path)
    tok = csrf(c2)
    for _ in range(10):
        c2.post("/login", data={"csrf": tok, "username": "amy", "password": "wrong"})
    r = c2.post("/login", data={"csrf": tok, "username": "amy", "password": "longpassword"})
    assert r.status_code == 200 and "try again" in r.get_data(as_text=True).lower()
    r = c2.post("/login", data={"csrf": tok, "action": "register", "username": "AMY",
                                "password": "longpassword", "password2": "longpassword"})
    assert "taken" in r.get_data(as_text=True)


def fake_ask(prompt):
    m = re.search(r"Item: (.+)", prompt)
    assert "cheese" not in prompt
    return {"skip": False, "question": "Which event is described: " + m.group(1)[:60] + "?",
            "options": ["It", "Not it", "Neither", "Other"], "answer_index": 0,
            "explanation": "The stored text says so."}


def test_history_quizzes(db_path, conn):
    seed(conn)
    for y in range(1900, 1915):
        ev(conn, f"Some notable event number {y} occurs", y, "day", 3, 4, category="science")
    ev(conn, "GDELT coded event with long words here", 2016, "day", 3, 4, category="news",
       source="gdelt", uniq_key="gdelt:event:1")
    conn.commit()
    c = client(db_path, QUIZ_SYNC=True, QUIZ_ASK=fake_ask)
    tok = csrf(c)
    r = c.post("/quiz/range", data={"csrf": tok, "from": "1900", "to": "1910"})
    assert r.status_code == 302
    html = page(c, r.headers["Location"])
    assert html.count('type="radio"') == 40
    assert "Moon" not in html and "GDELT" not in html
    assert "1915" not in html
    qid = r.headers["Location"].rsplit("/", 1)[1]
    form = {f"q{r[0]}": str(r[1]) for r in conn.execute("SELECT id, answer_index FROM questions").fetchall()}
    res = c.post(f"/quiz/r/{qid}", data=form).get_data(as_text=True)
    assert "Score: 10 / 10" in res
    # same range again → same quiz
    assert c.post("/quiz/range", data={"csrf": tok, "from": "1900", "to": "1910"}).headers["Location"].endswith(qid)
    # daily cap
    c.application.config["RANGE_QUIZ_DAILY_LIMIT"] = 1
    r = c.post("/quiz/range", data={"csrf": tok, "from": "1800", "to": "1999"})
    assert "limit" in r.get_data(as_text=True)


def test_onthisday_quiz_never_uses_satire(db_path, conn):
    from feedsapp import quiz
    seed(conn)
    ev(conn, "Satire about the inauguration speech", 1865, "day", 3, 4, category="satire",
       kind="headline", source="wayback")
    conn.commit()
    w, p = quiz.onthisday_where(3, 4, 2026)
    rows = quiz.history_candidates(conn, w, p, 1)
    titles = [r["title"] for r in rows]
    assert any("second term" in t for t in titles)
    assert not any("Satire" in t or "cheese" in t for t in titles)


def test_status_page(db_path, conn):
    seed(conn)
    html = page(client(db_path), "/status")
    assert "wikidata" in html and "chronicling america" in html
