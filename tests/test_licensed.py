"""Approved sources: whole articles only from publishers whose licence allows it."""
from fakes import FakeClient, Resp
from feedsapp import db, licensed, reader
from feedsapp.fetcher import store_items
from feedsapp.web import create_app

PARA = "Researchers measured the effect across twelve cities over three years. "
PAGE = ("<html><head><meta name='author' content='Jane Roe'><title>t</title></head><body>"
        "<header><nav><a href='/'>Home</a> Menu Menu</nav></header>"
        "<div class='sidebar'><p>" + "Most read story teaser. " * 30 + "</p></div>"
        "<article><h1>Big finding</h1><div itemprop='articleBody'>"
        "<p>" + PARA * 6 + "</p><figure><img src='https://images.theconversation.com/x.jpg' alt='A lab'></figure>"
        "<div class='share-buttons'><p>Share on everything everywhere right now please</p></div>"
        "<h2>What it means</h2><p>" + PARA * 4 + "</p>"
        "<aside><p>Related: another story you might like a lot.</p></aside>"
        "<p>Last line &amp; done.</p></div></article>"
        "<footer><p>" + "Copyright footer text. " * 20 + "</p></footer></body></html>")


def test_match_only_approved_https_hosts(monkeypatch):
    assert licensed.match("https://theconversation.com/some-article-123")["key"] == "theconversation"
    assert licensed.match("http://theconversation.com/x") is None
    assert licensed.match("https://www.bbc.co.uk/news/x") is None
    assert licensed.match("https://evil.example/?u=theconversation.com") is None
    monkeypatch.setenv("APPROVED_SOURCES_OFF", "theconversation")
    assert licensed.match("https://theconversation.com/x") is None


def test_find_body_keeps_article_drops_chrome():
    src = licensed.by_key("theconversation")
    frag, author = licensed.find_body(PAGE, src["select"])
    assert author == "Jane Roe"
    blocks = reader.html_to_blocks(licensed.clean_fragment(frag), "https://theconversation.com/a")
    text = " ".join(b.get("x", "") for b in blocks)
    assert "Researchers measured" in text and "What it means" in text and "Last line & done." in text
    for junk in ("Most read", "Share on", "Related:", "Copyright footer", "Menu"):
        assert junk not in text


def test_generic_density_fallback():
    frag, _ = licensed.find_body(PAGE.replace("itemprop='articleBody'", "class='x'").replace("<article>", "<div>")
                                 .replace("</article>", "</div>"), [("class", "nomatch")])
    blocks = reader.html_to_blocks(licensed.clean_fragment(frag))
    assert "Researchers measured" in " ".join(b.get("x", "") for b in blocks)


def add_item(conn, link, category="news"):
    f = db.upsert_feed(conn, "https://theconversation.com/us/articles.atom", "The Conversation",
                       "https://theconversation.com/us", category=category)[0]
    store_items(conn, f, [{"title": "Big finding", "link": link, "summary": "Short teaser.",
                           "published_at": db.now() - 60, "content": "Short teaser."}])
    conn.commit()
    return conn.execute("SELECT id FROM items").fetchone()[0]


def app_client(db_path, publisher):
    app = create_app(db_path)
    app.testing = True
    app.config["READER_CLIENT"] = FakeClient([])
    app.config["PUBLISHER_CLIENT"] = publisher
    return app.test_client()


def test_article_shown_with_credit_and_licence(db_path, conn):
    link = "https://theconversation.com/big-finding-123"
    iid = add_item(conn, link)
    fake = FakeClient([("theconversation.com", Resp(200, PAGE))])
    c = app_client(db_path, fake)
    html = c.get(f"/i/{iid}").get_data(as_text=True)
    assert "Researchers measured" in html
    assert "Jane Roe. This article is republished from The Conversation" in html
    assert 'href="https://creativecommons.org/licenses/by-nd/4.0/"' in html
    assert f'<link rel="canonical" href="{link}">' in html
    assert "images.theconversation.com" not in html          # images off for this source
    assert "Most read" not in html
    c.get(f"/i/{iid}")
    assert len(fake.calls) == 1                               # fetched once, then stored


def test_failed_publisher_fetch_falls_back(db_path, conn):
    iid = add_item(conn, "https://theconversation.com/gone-1")
    c = app_client(db_path, FakeClient([]))
    html = c.get(f"/i/{iid}").get_data(as_text=True)
    assert "Short teaser." in html and "allows its articles to be shown here" in html
    assert reader.load(conn, iid)["chars"] == 0


def test_no_edits_source_not_cut_short(db_path, conn):
    iid = add_item(conn, "https://theconversation.com/long-1")
    huge = PAGE.replace(PARA * 6, PARA * 2000)
    c = app_client(db_path, FakeClient([("theconversation.com", Resp(200, huge))]))
    html = c.get(f"/i/{iid}").get_data(as_text=True)
    assert "cut here" not in html and "too long to show whole" in html


def test_other_sites_never_fetched(db_path, conn):
    f = db.upsert_feed(conn, "https://news.example/rss", "News", "https://news.example/", category="news")[0]
    store_items(conn, f, [{"title": "Elsewhere", "link": "https://news.example/a", "summary": "S.",
                           "published_at": db.now() - 60, "content": "S."}])
    conn.commit()
    iid = conn.execute("SELECT id FROM items").fetchone()[0]
    fake = FakeClient([])
    app_client(db_path, fake).get(f"/i/{iid}")
    assert fake.calls == []


def test_auto_seed_steps_resume(conn, monkeypatch):
    import time
    from feedsapp import seeding
    monkeypatch.setenv("AUTO_SEED", "1")
    monkeypatch.setattr(seeding, "seed_steps", lambda: [("licensed", ""), ("x", "1"), ("x", "2")])
    done = []

    def step(conn_, s, lc, cc):
        if s[0] == "licensed":
            time.sleep(0.6)                               # uses up this run's time
            return seeding.seed_licensed(conn_)          # known feed URLs, no network
        done.append(s)
        return 0
    monkeypatch.setattr(seeding, "run_seed_step", step)
    # Only ~one step fits in this deadline (each step needs 25 s of headroom).
    assert seeding.auto_seed(conn, time.time() + 25.5, object(), object()).startswith("1/3")
    n = conn.execute("SELECT COUNT(*) FROM feeds WHERE source_list = 'approved-sources'").fetchone()[0]
    assert n == sum(1 for s in licensed.enabled_sources() if s["feeds"])
    assert seeding.auto_seed(conn, time.time() + 100, object(), object()).startswith("done")
    assert done == [("x", "1"), ("x", "2")]
    assert seeding.auto_seed(conn, time.time() + 100) is None       # never again (approved done in step 1)


def test_auto_seed_skips_seeded_database(conn, monkeypatch):
    import time
    from feedsapp import seeding
    monkeypatch.setenv("AUTO_SEED", "1")
    db.upsert_feed(conn, "https://a.example/rss", "A")
    assert seeding.auto_seed(conn, time.time() + 100) is None
    assert db.get_meta(conn, "seed_pos") == "done"
    # The next run adds the approved publishers once.
    assert seeding.auto_seed(conn, time.time() + 100).startswith("added")
    assert conn.execute("SELECT COUNT(*) FROM feeds WHERE source_list='approved-sources'").fetchone()[0] > 0
    assert seeding.auto_seed(conn, time.time() + 100) is None


def test_seed_steps_cover_all_lists():
    from feedsapp import seeding
    kinds = [k for k, _ in seeding.seed_steps()]
    assert kinds[0] == "licensed" and kinds[-1] == "satire"
    assert kinds.index("journalists") < kinds.index("satire") and "news_rss" in kinds


def test_small_marked_box_loses_to_article():
    page = ("<div class='content-body'><p>" + "We do not use AI to write articles. " * 8 + "</p></div>"
            "<article><p>" + PARA * 20 + "</p></article>")
    frag, _ = licensed.find_body(page, [("class", "content-body"), "article"])
    assert "Researchers measured" in frag and "do not use AI" not in frag
