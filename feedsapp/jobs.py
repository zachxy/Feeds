"""Background jobs: fetch every 30 minutes, quiz daily at 6:00 local time."""
import logging
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler

from . import config, db, fetcher, lang as langs, quiz, topics

log = logging.getLogger(__name__)


def run_fetch(db_path=None):
    conn = db.connect(db_path)
    try:
        while langs.fill_missing(conn, 5000):     # older items, once
            pass
        while topics.fill_missing(conn, 5000):
            pass
        fetcher.fetch_all(conn)
    finally:
        conn.close()


def run_quiz(db_path=None):
    conn = db.connect(db_path)
    tz = config.env("TZ_NAME")
    try:
        today = datetime.now(ZoneInfo(tz)).date() if tz else datetime.now().date()
        quiz.generate(conn, today.isoformat())
        quiz.generate_onthisday(conn, today)
    finally:
        conn.close()


def local_today():
    tz = config.env("TZ_NAME")
    return datetime.now(ZoneInfo(tz)) if tz else datetime.now()


QUIZ_MIN_BUDGET = 90    # a run needs this long to write any questions at all


def run_work(conn, budget=50, ask=None, client=None):
    """One scheduled run on a serverless host, called through /cron/work
    every few minutes. Within `budget` seconds it seeds an empty database,
    writes quizzes (today's news quiz once it is past 6:00 local time, this
    day in history, and any asked for on the site) with up to half the time,
    then fetches as many due feeds as time allows. Every step saves as it
    goes and the next run carries on. Returns a summary dict."""
    start_t = time.time()
    deadline = start_t + budget
    out = {}
    from . import seeding
    seeded = seeding.auto_seed(conn, deadline)
    if seeded:
        out["seed"] = seeded
    # Items stored before languages were recorded, a few thousand per run.
    # Items stored before topics were recorded, likewise. Both stop after
    # 40 seconds so fetching always gets most of the run.
    fill_until = min(deadline - 30, start_t + 40)
    done = sum(langs.fill_missing(conn, 2000) for _ in range(5) if time.time() < fill_until)
    if done:
        out["languages_set"] = done
    done = sum(topics.fill_missing(conn, 2000) for _ in range(5) if time.time() < fill_until)
    if done:
        out["topics_set"] = done
    if budget < QUIZ_MIN_BUDGET:
        out["quizzes"] = f"skipped: WORK_BUDGET_SECONDS is under {QUIZ_MIN_BUDGET}"
    else:
        # Quiz writing stops starting AI calls well before half time: a call
        # in flight can run past its deadline.
        quiz_deadline = start_t + budget / 2
        now = local_today()
        today = now.date().isoformat()
        if now.hour >= 6:
            qid = quiz.generate(conn, today, ask=ask, deadline=quiz_deadline)
            row = conn.execute("SELECT id, status FROM quizzes WHERE kind = 'daily' AND params = ''"
                               " AND quiz_date = ?", (today,)).fetchone()
            out["daily_quiz"] = quiz_summary(conn, row) if row else None
            if qid:
                quiz.ensure_quiz(conn, "onthisday", f"{now:%m-%d}", today)
        out["history_quizzes"] = quiz.fill_pending(conn, quiz_deadline, ask)
    out["new_items"] = fetcher.fetch_all(conn, client, workers=16, deadline=deadline)
    out["seconds"] = round(time.time() - start_t, 1)
    return out


def quiz_summary(conn, row):
    p = quiz.progress(conn, row["id"])
    n = conn.execute("SELECT COUNT(*) FROM questions WHERE quiz_id = ?", (row["id"],)).fetchone()[0]
    s = f"{row['status']}: {n} questions, {p['skipped']} stories skipped, {p['errors']} errors"
    return s + (f" (last: {p['last_error']})" if p["last_error"] else "")


def start(db_path=None):
    tz = config.env("TZ_NAME") or None
    sched = BackgroundScheduler(timezone=tz) if tz else BackgroundScheduler()
    sched.add_job(run_fetch, "interval", minutes=30, args=[db_path], id="fetch",
                  max_instances=1, coalesce=True,
                  next_run_time=datetime.now(sched.timezone) + timedelta(seconds=5))
    sched.add_job(run_quiz, "cron", hour=6, minute=0, args=[db_path], id="quiz",
                  max_instances=1, coalesce=True, misfire_grace_time=6 * 3600)
    # Catch up if the server was down at 6:00: once the first fetch has had time to run.
    now = datetime.now(sched.timezone)
    if now.hour >= 6:
        conn = db.connect(db_path)
        try:
            missing = not conn.execute("SELECT 1 FROM quizzes WHERE kind = 'daily' AND quiz_date = ?",
                                       (now.date().isoformat(),)).fetchone()
            db.check_size(conn, db_path)
        finally:
            conn.close()
        if missing:
            sched.add_job(run_quiz, "date", run_date=now + timedelta(minutes=20),
                          args=[db_path], id="quiz-catchup")
    sched.start()
    log.info("scheduler started (tz=%s)", sched.timezone)
    return sched
