"""Background jobs: fetch every 30 minutes, quiz daily at 6:00 local time."""
import logging
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler

from . import config, db, fetcher, lang as langs, quiz

log = logging.getLogger(__name__)


def run_fetch(db_path=None):
    conn = db.connect(db_path)
    try:
        while langs.fill_missing(conn, 5000):     # older items, once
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


QUIZ_MIN_BUDGET = 200   # writing a quiz takes minutes of API calls


def run_work(conn, budget=50, ask=None, client=None):
    """One scheduled run on a serverless host, called through /cron/work
    every few minutes. Within `budget` seconds it writes requested history
    quizzes, makes today's quizzes once it is past 6:00 local time, and then
    fetches as many due feeds as time allows. Each step picks up where the
    last run stopped. Quizzes are only written when the budget is at least
    QUIZ_MIN_BUDGET seconds (the host must allow functions that long).
    Returns a summary dict."""
    start_t = time.time()
    deadline = start_t + budget
    out = {}
    from . import seeding
    seeded = seeding.auto_seed(conn, deadline)
    if seeded:
        out["seed"] = seeded
    # Items stored before languages were recorded, a few thousand per run.
    done = sum(langs.fill_missing(conn, 2000) for _ in range(5) if time.time() < deadline - 30)
    if done:
        out["languages_set"] = done
    if budget < QUIZ_MIN_BUDGET:
        out["quizzes"] = f"skipped: WORK_BUDGET_SECONDS is under {QUIZ_MIN_BUDGET}"
    else:
        out["history_quizzes"] = quiz.fill_pending(conn, deadline - budget / 2, ask)
    now = local_today()
    today = now.date().isoformat()
    if budget >= QUIZ_MIN_BUDGET and now.hour >= 6 and time.time() < deadline - 150:
        have = conn.execute("SELECT 1 FROM quizzes WHERE kind = 'daily' AND quiz_date = ?",
                            (today,)).fetchone()
        tries = int(db.get_meta(conn, "daily_quiz_tries:" + today, "0"))
        if not have and tries < 3:      # a day with too few stories isn't retried forever
            db.set_meta(conn, "daily_quiz_tries:" + today, str(tries + 1))
            conn.commit()
            out["daily_quiz"] = quiz.generate(conn, today, ask=ask)
        else:
            out["daily_quiz"] = "done" if have else "gave up"
        if time.time() < deadline - 150:
            qid, status, created = quiz.ensure_quiz(conn, "onthisday", f"{now:%m-%d}", today)
            out["onthisday_quiz"] = status
    out["new_items"] = fetcher.fetch_all(conn, client, workers=16, deadline=deadline)
    out["seconds"] = round(time.time() - start_t, 1)
    return out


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
