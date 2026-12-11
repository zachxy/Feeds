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

    qid = quiz.generate(conn, "2026-12-10", NOW, ask=fake_ask)
    assert qid
    for p in prompts:
        assert "Satire" not in p and "Opinion Site" not in p and "killed" not in p
    q, questions = quiz.load(conn, "2026-12-10")
    assert len(questions) == 2  # library story was skipped
    first = questions[0]
    assert first["options"][first["answer_index"]] == "310"   # still right after shuffle
    assert {s["link"] for s in first["sources"]} == {"https://alpha.com/1", "https://beta.org/1"}
    assert first["explanation"]
    # one quiz per day
    assert quiz.generate(conn, "2026-12-10", NOW, ask=fake_ask) == qid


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
    assert conn.execute("SELECT COUNT(*) FROM quizzes").fetchone()[0] == 0


def test_prompt_uses_only_stored_text(conn):
    setup_news(conn)
    c = quiz.pick_stories(conn, NOW)[0]
    p = quiz.build_prompt(c)
    for r in c:
        assert r["title"] in p
    assert json.dumps(quiz.QUESTION_SCHEMA)  # schema is serializable for the API
