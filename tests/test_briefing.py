"""The daily briefing (/today): saving, sources, the page."""
import json
import os

import pytest

from feedsapp import briefing, db
from feedsapp.fetcher import store_items
from feedsapp.web import create_app


def make(db_path):
    app = create_app(db_path)
    app.testing = True
    return app.test_client()


def sample(sources):
    return {"title": "Briefing", "intro": "intro text", "note": "a note",
            "sections": [{"heading": "Need to know", "kind": "need", "stories": [
                {"title": "Big story.", "paragraphs": ["What happened <b>here</b>."],
                 "bullets": ["one detail"], "sources": sources}]},
                {"heading": "Small talk", "kind": "talk", "stories": [
                    {"title": "Sport.", "paragraphs": ["A result."], "say": "Did you see it?"}]}]}


def test_save_resolves_sources_and_skips_satire(conn):
    news = db.upsert_feed(conn, "https://n.example/rss", "News Co", category="news")[0]
    sat = db.upsert_feed(conn, "https://s.example/rss", "Joke Co", category="satire")[0]
    now = db.now()
    store_items(conn, news, [{"title": "Parliament passes the budget", "link": "https://n.example/1",
                              "summary": "", "published_at": now}])
    store_items(conn, sat, [{"title": "Area man passes budget", "link": "https://s.example/1",
                             "summary": "", "published_at": now}])
    nid = conn.execute("SELECT id FROM items WHERE feed_id = ?", (news,)).fetchone()[0]
    sid = conn.execute("SELECT id FROM items WHERE feed_id = ?", (sat,)).fetchone()[0]
    missing = briefing.save(conn, "2026-12-13", sample([nid, sid, "passes the budget", "nothing like this"]))
    day, content, made_by = briefing.load(conn)
    assert day == "2026-12-13" and made_by == "hand"
    assert content["sections"][0]["stories"][0]["sources"] == [nid]      # text matched the same item
    assert any("satire" in m for m in missing) and "nothing like this" in missing


def test_bad_briefings_are_refused(conn):
    with pytest.raises(briefing.BriefingError):
        briefing.save(conn, "13 Dec", sample([]))
    with pytest.raises(briefing.BriefingError):
        briefing.save(conn, "2026-12-13", {"sections": []})
    with pytest.raises(briefing.BriefingError):
        briefing.save(conn, "2026-12-13", {"sections": [{"kind": "gossip", "stories": []}]})


def test_today_page(db_path, conn):
    c = make(db_path)
    assert "No briefing yet" in c.get("/today").get_data(as_text=True)
    f = db.upsert_feed(conn, "https://n.example/rss", "News Co", category="news")[0]
    store_items(conn, f, [{"title": "Parliament passes the budget", "link": "https://n.example/1",
                           "summary": "", "published_at": db.now()}])
    iid = conn.execute("SELECT id FROM items").fetchone()[0]
    briefing.save(conn, "2026-12-12", sample([iid]))
    briefing.save(conn, "2026-12-13", sample([iid]))
    page = c.get("/today").get_data(as_text=True)
    assert "Big story." in page and "Did you see it?" in page
    assert "&lt;b&gt;here" in page                         # text is escaped
    assert f'href="/i/{iid}"' in page and "News Co" in page
    assert 'href="/today/2026-12-12"' in page               # past briefings
    assert "Big story." in c.get("/today/2026-12-12").get_data(as_text=True)
    assert c.get("/today/2026-01-01").status_code == 404
    assert c.get("/today/nope").status_code == 404
    assert 'href="/today">today</a>' in c.get("/").get_data(as_text=True)


def test_shipped_briefing_files_are_valid():
    folder = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "briefings")
    for name in os.listdir(folder):
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            briefing.validate(json.load(f))
