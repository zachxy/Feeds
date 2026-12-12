import json

from feedsapp import db, quiz
from feedsapp.fetcher import store_items

NOW = 1796900000


def feed(conn, url, cat, title, review=0):
    fid, _ = db.upsert_feed(conn, url, title, category=cat, needs_review=review)
    return fid


def item(title, link, summary="", hours_ago=2):
    return {"title": title, "link": link, "summary": summary, "published_at": NOW - hours_ago * 3600}


def setup_news(conn):
    a = feed(conn, "https://alpha.com/rss", "news", "Alpha")
    b = feed(conn, "https://beta.org/rss", "news", "Beta")
    c = feed(conn, "https://gamma.net/rss", "local", "Gamma")
    s = feed(conn, "https://satire.example/rss", "satire", "Satire Site")
    o = feed(conn, "https://opinion.example/rss", "opinion", "Opinion Site")
    u = feed(conn, "https://unreviewed.example/rss", "news", "Unreviewed", review=1)
    sp = feed(conn, "https://sports.example/rss", "sports", "Sports")
    store_items(conn, a, [
        item("Parliament passes national clean water bill", "https://alpha.com/1", "The bill passed 310 to 120."),
        item("Central bank holds interest rate at 4 percent", "https://alpha.com/2", "Rate unchanged."),
        item("Three killed in highway crash", "https://alpha.com/3"),
        item("Old story outside window", "https://alpha.com/4", hours_ago=60),
    ])
    store_items(conn, b, [
        item("Clean water bill passes parliament after long debate", "https://beta.org/1", "Lawmakers voted 310-120."),
        item("Interest rate held at 4 percent by central bank", "https://beta.org/2"),
    ])
    store_items(conn, c, [item("Town opens new public library branch", "https://gamma.net/1")])
    store_items(conn, s, [item("Parliament passes clean water bill, water unimpressed", "https://satire.example/1")])
    store_items(conn, o, [item("Why the clean water bill is a mistake", "https://opinion.example/1")])
    store_items(conn, u, [item("Clean water bill passes parliament", "https://unreviewed.example/1")])
    store_items(conn, sp, [item("Home team wins clean water cup", "https://sports.example/1")])


def test_candidates_exclude_satire_opinion_unreviewed_sensitive(conn):
    setup_news(conn)
    links = {r["link"] for r in quiz.candidate_items(conn, NOW, 48)}
    assert "https://satire.example/1" not in links
    assert "https://opinion.example/1" not in links
    assert "https://unreviewed.example/1" not in links
    assert "https://sports.example/1" not in links      # not in default QUIZ_CATEGORIES
    assert "https://alpha.com/3" not in links            # tragedy
    assert "https://alpha.com/4" not in links            # older than 48 hours
    assert "https://gamma.net/1" in links


def test_multi_source_stories_first(conn):
    setup_news(conn)
    clusters = quiz.pick_stories(conn, NOW)
    top = [sorted(r["link"] for r in c) for c in clusters[:2]]
    assert ["https://alpha.com/1", "https://beta.org/1"] in top
    assert ["https://alpha.com/2", "https://beta.org/2"] in top
    assert quiz.independent_sources(clusters[0]) == 2
    assert len(clusters[2]) == 1


def test_generate_stores_questions(conn):
    setup_news(conn)
    prompts = []

    def fake_ask(prompt):
        prompts.append(prompt)
        if "library" in prompt:
            return {"skip": True, "question": "", "options": [], "answer_index": 0, "explanation": ""}
        return {"skip": False, "question": "How many votes did the bill get?",
                "options": ["310", "120", "200", "150"], "answer_index": 0,
                "explanation": "The sources say the bill passed 310 to 120."}

    # Only two stories can be asked about: not enough to publish yet.
    assert quiz.generate(conn, "2026-12-10", NOW, ask=fake_ask) is None
    for p in prompts:
        assert "Satire" not in p and "Opinion Site" not in p and "killed" not in p
    q, questions = quiz.load(conn, "2026-12-10")
    assert q["status"] == "working" and len(questions) == 2   # library story was skipped
    water = next(x for x in questions if "alpha.com/1" in json.dumps(x["sources"]))
    assert water["options"][water["answer_index"]] == "310"   # still right after shuffle
    assert {s["link"] for s in water["sources"]} == {"https://alpha.com/1", "https://beta.org/1"}
    assert water["explanation"]
    # A later run with a new story carries on: earlier stories aren't asked again.
    n = len(prompts)
    store_items(conn, conn.execute("SELECT id FROM feeds WHERE title='Gamma'").fetchone()[0],
                [item("City council approves new bus routes for the north side", "https://gamma.net/2")])
    qid = quiz.generate(conn, "2026-12-10", NOW, ask=fake_ask)
    assert qid and len(prompts) == n + 1
    q, questions = quiz.load(conn, "2026-12-10")
    assert q["status"] == "ready" and [x["id"] for x in questions] == sorted(x["id"] for x in questions)
    assert len(questions) == 3
    # one quiz per day
    assert quiz.generate(conn, "2026-12-10", NOW, ask=fake_ask) == qid
    assert len(prompts) == n + 1


def test_failed_calls_dont_stop_the_rest(conn):
    setup_news(conn)
    store_items(conn, conn.execute("SELECT id FROM feeds WHERE title='Gamma'").fetchone()[0],
                [item("City council approves new bus routes for the north side", "https://gamma.net/2")])
    from feedsapp import llm

    def flaky(prompt):
        if "library" in prompt:
            raise llm.LLMError("API error 529: overloaded")
        return {"skip": False, "question": "Q?", "options": ["a", "b", "c", "d"], "answer_index": 1,
                "explanation": "E."}
    assert quiz.generate(conn, "2026-12-10", NOW, ask=flaky)
    qid = conn.execute("SELECT id FROM quizzes").fetchone()[0]
    p = quiz.progress(conn, qid)
    assert p["made"] == 3 and p["errors"] == 1 and "overloaded" in p["last_error"]


def test_stops_before_deadline(conn):
    import time
    setup_news(conn)
    calls = []
    quiz.generate(conn, "2026-12-10", NOW, ask=lambda p: calls.append(p) or {}, deadline=time.time() + 10)
    assert calls == []                      # not enough time for even one call
    assert conn.execute("SELECT status FROM quizzes").fetchone()[0] == "working"


def test_validate_rejects_bad_questions():
    good = {"skip": False, "question": "Q?", "options": ["a", "b", "c", "d"], "answer_index": 2, "explanation": "E."}
    assert quiz.validate(good)
    assert quiz.validate({**good, "options": ["a", "b", "c"]}) is None
    assert quiz.validate({**good, "options": ["a", "a", "c", "d"]}) is None
    assert quiz.validate({**good, "answer_index": 4}) is None
    assert quiz.validate({**good, "explanation": ""}) is None
    assert quiz.validate({**good, "skip": True}) is None


def test_shuffle_keeps_answer():
    q = {"question": "Q", "options": ["right", "w1", "w2", "w3"], "answer_index": 0, "explanation": "E"}
    for seed in range(20):
        s = quiz.shuffle_options(q, seed)
        assert s["options"][s["answer_index"]] == "right"
        assert sorted(s["options"]) == sorted(q["options"])


def test_no_questions_means_no_quiz(conn):
    assert quiz.generate(conn, "2026-12-10", NOW, ask=lambda p: {}) is None
    assert conn.execute("SELECT status FROM quizzes").fetchone()[0] == "working"
    assert quiz.load(conn, "2026-12-10")[1] == []


def test_prompt_uses_only_stored_text(conn):
    setup_news(conn)
    c = quiz.pick_stories(conn, NOW)[0]
    p = quiz.build_prompt(c)
    for r in c:
        assert r["title"] in p
    assert json.dumps(quiz.QUESTION_SCHEMA)  # schema is serializable for the API


def test_quiz_page_shows_latest_finished_while_writing(db_path, conn, monkeypatch):
    from feedsapp import jobs
    from feedsapp.web import create_app
    import datetime as dt
    monkeypatch.setattr(jobs, "local_today", lambda: dt.datetime(2026, 12, 11, 9))
    old, _, _ = quiz.ensure_quiz(conn, "daily", "", "2026-12-10")
    quiz._store_questions(conn, old, [{"question": "Old Q?", "options": ["a", "b", "c", "d"], "answer_index": 0,
                                       "explanation": "E.", "sources": []}])
    conn.execute("UPDATE quizzes SET status = 'ready' WHERE id = ?", (old,))
    new, _, _ = quiz.ensure_quiz(conn, "daily", "", "2026-12-11")
    conn.execute("UPDATE quizzes SET status = 'working' WHERE id = ?", (new,))
    conn.commit()
    app = create_app(db_path)
    app.testing = True
    html = app.test_client().get("/quiz").get_data(as_text=True)
    assert "Old Q?" in html and "being written (0 of 10" in html
    status = app.test_client().get("/status").get_data(as_text=True)
    assert "<td>working</td>" in status
