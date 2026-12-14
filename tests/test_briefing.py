"""The daily briefing (/today): saving, sources, the page."""
import json
import os
import re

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
    assert 'href="/today" class="on"' not in c.get("/").get_data(as_text=True) and '>Today</a>' in c.get("/").get_data(as_text=True)


def test_speed_reader(db_path, conn):
    c = make(db_path)
    assert c.get("/today/read").status_code == 404          # no briefing yet
    briefing.save(conn, "2026-12-13", sample([]))
    r = c.get("/today/read")
    page = r.get_data(as_text=True)
    assert r.status_code == 200 and "speed-read" in page
    nonce = re.search(r"script-src 'nonce-([^']+)'", r.headers["Content-Security-Policy"]).group(1)
    assert f'<script nonce="{nonce}">' in page               # only its own script may run
    data = json.loads(re.search(r'<script type="application/json" id="rd">(.*?)</script>', page, re.S).group(1))
    assert data[0]["text"] == "Big story. What happened <b>here</b>. one detail"
    assert data[1]["text"].endswith("If it comes up: Did you see it?")
    assert "<b>here" not in page                              # JSON is escaped in the page
    assert c.get("/today/2026-12-13/read").status_code == 200
    assert c.get("/today/2026-01-01/read").status_code == 404
    assert 'href="/today/2026-12-13/read"' in c.get("/today").get_data(as_text=True)
    assert "script-src" not in c.get("/today").headers["Content-Security-Policy"]


def test_shipped_briefing_files_are_valid():
    folder = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "briefings")
    for name in os.listdir(folder):
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            briefing.validate(json.load(f))


def seed_news(conn):
    """Two stories covered by three outlets each, one sports story, one list."""
    now = db.now()
    stories = [
        ("news", "Parliament passes budget after long night of votes", ""),
        ("news", "Central bank raises interest rates again to fight inflation", ""),
        ("sports", "City and Chelsea draw six goal thriller at the Etihad", "Haaland scored twice."),
        ("news", "The best winter coats to buy this week, ranked", ""),
    ]
    for n, site in enumerate(["a.example", "b.example", "c.example"]):
        for cat in ("news", "sports"):
            f = db.upsert_feed(conn, f"https://{site}/{cat}/rss", f"{site} {cat}", category=cat)[0]
            items = [{"title": t if n == 0 else f"{t} {['today', 'report'][n - 1]}",
                      "link": f"https://{site}/{cat}/{k}", "summary": summ, "published_at": now - 600 * k}
                     for k, (c, t, summ) in enumerate(stories) if c == cat]
            store_items(conn, f, items)
    return now


def test_draft_picks_covered_stories_without_ai(conn):
    seed_news(conn)
    assert briefing.draft(conn, "2026-12-14")
    assert not briefing.draft(conn, "2026-12-14")               # never twice
    day, content, made_by = briefing.load(conn)
    assert made_by == "auto"
    need = content["sections"][0]
    titles = " ".join(st["title"] for st in need["stories"])
    assert "Parliament passes budget" in titles and "interest rates" in titles
    assert "coats" not in titles                                 # lists aren't news
    assert all(len(st["sources"]) == 3 for st in need["stories"])
    sport = [s for s in content["sections"] if s["heading"] == "Sports"]
    assert sport and "Chelsea" in sport[0]["stories"][0]["title"]


def test_ai_writer_rewrites_and_saves_as_it_goes(conn):
    seed_news(conn)
    briefing.draft(conn, "2026-12-14")
    calls = []

    def ask(prompt):
        calls.append(prompt)
        assert "Headlines and summaries" in prompt
        if "interest rates" in prompt:
            return {"skip": True, "title": "", "paragraphs": [], "bullets": [], "say": ""}
        return {"skip": False, "title": "Written title.", "paragraphs": ["Written text."],
                "bullets": ["A detail."], "say": "Did you see that?"}

    status = briefing.write(conn, "2026-12-14", ask=ask)
    day, content, made_by = briefing.load(conn, "2026-12-14")
    assert made_by == "ai" and "0 to go" in status
    need = content["sections"][0]["stories"]
    assert len(need) == 1 and need[0]["title"] == "Written title."
    assert need[0]["say"] == ""                                  # no lines for need-to-know
    sport = content["sections"][1]["stories"][0]
    assert sport["say"] == "Did you see that?" and sport["written"]
    assert briefing.write(conn, "2026-12-14", ask=ask) == "nothing to write"


def test_no_credit_stops_the_run_and_keeps_the_draft(conn):
    from feedsapp.llm import LLMError
    seed_news(conn)
    briefing.draft(conn, "2026-12-14")
    calls = []

    def ask(prompt):
        calls.append(1)
        raise LLMError("API error 400: Your credit balance is too low")

    status = briefing.write(conn, "2026-12-14", ask=ask)
    assert "credit balance" in status and len(calls) <= briefing.WORKERS
    assert briefing.load(conn, "2026-12-14")[2] == "auto"


def test_hand_written_briefings_are_kept(conn):
    seed_news(conn)
    briefing.save(conn, "2026-12-14", sample([]))
    assert "nothing to write" in briefing.make(conn, "2026-12-14", ask=lambda p: {})
    assert briefing.load(conn, "2026-12-14")[2] == "hand"


def test_auto_briefing_page(db_path, conn):
    seed_news(conn)
    briefing.draft(conn, "2026-12-14")
    page = make(db_path).get("/today").get_data(as_text=True)
    assert "Your daily briefing: Monday, December 14, 2026" in page
    assert "Parliament passes budget" in page and "<h2>Small talk</h2>" in page and "<h3>Sports</h3>" in page
    assert "Picked automatically" in page


def seed_quizzable(conn):
    """Stories with names two outlets agree on."""
    now = db.now()
    heads = [
        ("music", "Gotye sues Doechii for $10 million over Anxiety sample",
         "Singer Gotye files lawsuit against Doechii over $10 million sample claim"),
        ("sports", "Ohio State receiver Jeremiah Smith wins the Heisman Trophy",
         "Heisman Trophy goes to Ohio State star Jeremiah Smith"),
        ("sports", "Celtics beat Spurs to win NBA Cup as Paul George sets record",
         "Paul George record helps Celtics to NBA Cup title over Spurs"),
        ("news", "Belgian prime minister Bart De Wever resigns over budget",
         "Bart De Wever quits as Belgium budget talks fail"),
        ("news", "Factory blast kills 11 in Serbia", "Serbia explosion kills 11"),
    ]
    for n, site in enumerate(["a.example", "b.example"]):
        for cat in ("news", "sports", "music"):
            f = db.upsert_feed(conn, f"https://{site}/{cat}/rss", f"{site} {cat}", category=cat)[0]
            store_items(conn, f, [{"title": h[1 + n], "link": f"https://{site}/{cat}/{k}", "summary": "",
                                   "published_at": now - 60 * k} for k, h in enumerate(heads) if h[0] == cat])
    ids = {r["title"]: r["id"] for r in conn.execute("SELECT id, title FROM items")}
    stories = [{"title": h[1], "paragraphs": [], "sources": [ids[h[1]], ids[h[2]]]} for h in heads]
    content = {"sections": [{"heading": "Need to know", "kind": "need", "stories": [stories[3], stories[4]]},
                            {"heading": "Small talk", "kind": "talk", "stories": stories[:3]}]}
    briefing.save(conn, "2026-12-14", content)


def test_briefing_quiz_fill_in_the_blank_without_ai(db_path, conn):
    from feedsapp import briefquiz
    seed_quizzable(conn)
    status = briefquiz.make(conn, "2026-12-14", use_ai=False)
    assert status.startswith("ready (fill in the blank")
    q, questions, made = briefquiz.load(conn, "2026-12-14")
    assert made == "cloze" and len(questions) >= 3
    text = " ".join(x["question"] for x in questions)
    assert "Serbia" not in text and "kills" not in text            # never about deaths
    for x in questions:
        assert "_____" in x["question"] and len(set(x["options"])) == 4
        answer = x["options"][x["answer_index"]]
        assert answer not in x["question"] and x["sources"]
    assert briefquiz.make(conn, "2026-12-14", use_ai=False) == "ready"
    c = make(db_path)
    page = c.get("/today/2026-12-14").get_data(as_text=True)
    assert 'href="/quiz/briefing/2026-12-14"' in page
    qpage = c.get("/quiz/briefing").get_data(as_text=True)
    assert "Fill in the blank" in qpage and "the briefing for 2026-12-14" in qpage
    assert c.get("/quiz/briefing/2026-01-01").status_code == 404


def test_briefing_quiz_with_ai_and_after_billing_error(conn):
    from feedsapp import briefquiz
    from feedsapp.llm import LLMError
    seed_quizzable(conn)

    def ask(prompt):
        return {"skip": False, "question": "Who won?", "options": ["A", "B", "C", "D"],
                "answer_index": 1, "explanation": "B won."}
    assert briefquiz.make(conn, "2026-12-14", ask=ask) == "ready (AI)"
    assert briefquiz.load(conn, "2026-12-14")[2] == "ai"
    conn.execute("DELETE FROM quizzes")
    conn.commit()

    def broke(prompt):
        raise LLMError("API error 400: Your credit balance is too low")
    status = briefquiz.make(conn, "2026-12-14", ask=broke)
    assert status.startswith("ready (fill in the blank")


def test_headline_speed_reader(db_path, conn):
    import re as _re
    from feedsapp import items as _items, speedread
    from feedsapp.web import create_app, reader_back
    now = int(__import__("time").time())
    fid, _ = __import__("feedsapp.db", fromlist=["x"]).upsert_feed(conn, "https://s.example/f", title="Spoof", category="satire")
    for n in range(3):
        _items.add_headline_at(conn, ts=now - 60 * n, source="feed", category="satire" if n == 1 else "news",
                               title=["Rates held steady again", "Area man buys moon", "Harbour bridge reopens early"][n], link=f"https://x.example/{n}", feed_id=fid if n == 1 else None,
                               source_name="Wire")
    conn.commit()
    c = create_app(db_path).test_client()
    home = c.get("/").get_data(as_text=True)
    assert 'href="/?read=1">speed-read these headlines' in home
    r = c.get("/?read=1&at=1")
    page = r.get_data(as_text=True)
    assert r.status_code == 200 and "nonce-" in r.headers["Content-Security-Policy"]
    assert "Harbour bridge reopens early" in page and "[satire]" in page and "headline 2 of 3" not in page
    assert "[satire] Area man buys moon" in page
    link = _re.search(r'href="(/i/\d+\?back=[^"]+)"', page).group(1).replace("&amp;", "&")
    art = c.get(link).get_data(as_text=True)
    assert "keep speed-reading" in art
    assert reader_back("/?read=1&at=3") and reader_back("/today/read?at=2")
    assert not reader_back("//evil.example/read") and not reader_back("/about") and not reader_back("javascript:x/read")
    assert speedread.section_for({"published_at": None, "precision": "year", "year": -499}, now) == "5th century BCE"
    assert speedread.section_for({"published_at": None, "precision": "year", "year": 1215}, now) == "13th century"
