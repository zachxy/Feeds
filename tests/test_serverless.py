"""Serverless (Vercel) mode: setup errors, /cron/work, quizzes without threads."""
import re

from feedsapp import db, items, jobs, quiz
from feedsapp.web import create_app

from test_archive_web import csrf, fake_ask


def test_missing_database_url_explains_instead_of_crashing(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    r = create_app().test_client().get("/anything")
    assert r.status_code == 503 and "DATABASE_URL" in r.get_data(as_text=True)


def test_bad_database_url_explains(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none?connect_timeout=2")
    html = create_app().test_client().get("/").get_data(as_text=True)
    assert "could not be opened" in html and "nobody" not in html     # no connection string leaked


def serverless_client(db_path, monkeypatch, **cfg):
    monkeypatch.setenv("SERVERLESS", "1")
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    app = create_app(db_path)
    app.testing = True
    app.config.update(cfg)
    return app.test_client()


def test_cron_needs_the_secret(db_path, conn, monkeypatch):
    c = serverless_client(db_path, monkeypatch)
    assert c.get("/cron/work").status_code == 404
    assert c.get("/cron/work", headers={"Authorization": "Bearer wrong"}).status_code == 404
    r = c.get("/cron/work", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200 and "new_items" in r.get_json()
    assert "skipped" in r.get_json()["quizzes"]          # default 50 s budget: fetch only
    monkeypatch.delenv("CRON_SECRET")
    assert c.get("/cron/work", headers={"Authorization": "Bearer "}).status_code == 404


def test_range_quiz_waits_for_cron(db_path, conn, monkeypatch):
    for y in range(1900, 1915):
        items.add(conn, source="wikidata", kind="event", category="science", year=y, precision="year",
                  title=f"Some notable event number {y} occurs", uniq_key=f"e{y}", link=f"https://x.example/{y}")
    conn.commit()
    c = serverless_client(db_path, monkeypatch, QUIZ_ASK=fake_ask)
    assert c.application.config["SESSION_COOKIE_SECURE"]
    c.application.config["SESSION_COOKIE_SECURE"] = False      # test client is plain http
    tok = csrf(c)
    r = c.post("/quiz/range", data={"csrf": tok, "from": "1900", "to": "1910"})
    assert r.status_code == 302
    page = c.get(r.headers["Location"]).get_data(as_text=True)
    assert "being written" in page                          # no thread: still pending
    monkeypatch.setenv("WORK_BUDGET_SECONDS", "300")
    out = c.post("/cron/work", headers={"Authorization": "Bearer s3cret"}).get_json()
    assert out["history_quizzes"] == 1
    page = c.get(r.headers["Location"]).get_data(as_text=True)
    assert len(re.findall(r'type="radio"', page)) == 40


def test_fill_pending_skips_locked_and_fails_empty(conn):
    import time
    qid, _, _ = quiz.ensure_quiz(conn, "range", "0..1", "2026-01-01")
    db.set_meta(conn, f"quiz_lock:{qid}", str(time.time()))         # another run is writing it
    conn.commit()
    assert quiz.fill_pending(conn, time.time() + 1000, ask=fake_ask) == 0
    db.set_meta(conn, f"quiz_lock:{qid}", str(time.time() - quiz.LOCK_SECONDS - 5))   # that run died
    conn.commit()
    assert quiz.fill_pending(conn, time.time() + 1000, ask=fake_ask) == 1
    assert conn.execute("SELECT status FROM quizzes WHERE id = ?", (qid,)).fetchone()[0] == "failed"
    assert "no suitable" in quiz.progress(conn, qid)["last_error"]


def test_daily_quiz_carried_on_each_run(conn, monkeypatch):
    calls = []
    monkeypatch.setattr(quiz, "generate", lambda c, d, ask=None, deadline=None: calls.append((d, deadline)))
    monkeypatch.setattr(jobs.fetcher, "fetch_all", lambda *a, **k: 0)

    class Six:
        hour = 7

        def date(self):
            import datetime
            return datetime.date(2026, 12, 11)

        def __format__(self, spec):
            return "12-11"

    monkeypatch.setattr(jobs, "local_today", lambda: Six())
    for _ in range(5):
        jobs.run_work(conn, budget=300)
    assert len(calls) == 5 and all(d == "2026-12-11" and dl for d, dl in calls)
    jobs.run_work(conn, budget=50)
    assert len(calls) == 5                   # too short a run for quizzes


def test_cron_work_answers_at_time_limit(db_path, conn, monkeypatch):
    """A step that overruns still gets an answer back before the host's limit."""
    import time as _t
    from feedsapp import jobs
    c = serverless_client(db_path, monkeypatch)
    monkeypatch.setenv("WORK_BUDGET_SECONDS", "-14")   # join waits 1 s
    monkeypatch.setattr(jobs, "run_work", lambda *a, **k: _t.sleep(3) or {"new_items": 1})
    t0 = _t.time()
    out = c.post("/cron/work", headers={"Authorization": "Bearer s3cret"}).get_json()
    assert out["partial"] is True and _t.time() - t0 < 2.5


def test_briefing_writer_gets_time_after_slow_steps(conn, monkeypatch):
    """Earlier steps can take most of a third of the run; the writer still runs."""
    import time as _t
    from feedsapp import briefing, jobs
    seen = {}
    monkeypatch.setattr(jobs, "local_today", lambda: __import__("datetime").datetime(2026, 12, 14, 7))
    monkeypatch.setattr(jobs.langs, "fill_missing", lambda c, n: (_t.sleep(0.01), 0)[1])

    def fake_make(c, day, ask=None, deadline=None):
        seen["left"] = deadline - _t.time()
        return "ok"
    monkeypatch.setattr(briefing, "make", fake_make)
    monkeypatch.setattr(jobs.quiz, "generate", lambda *a, **k: None)
    monkeypatch.setattr(jobs.quiz, "fill_pending", lambda *a, **k: 0)
    monkeypatch.setattr(jobs.fetcher, "fetch_all", lambda *a, **k: 0)
    jobs.run_work(conn, budget=240)
    assert seen["left"] > briefing.CALL_SECONDS
