"""Background jobs: fetch every 30 minutes, quiz daily at 6:00 local time."""
import logging
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler

from . import briefing, briefquiz, config, db, fetcher, lang as langs, llm, quiz, topics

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


def run_briefing(db_path=None):
    conn = db.connect(db_path)
    try:
        day = local_today().date().isoformat()
        log.info("briefing: %s", briefing.make(conn, day))
        log.info("briefing quiz: %s", briefquiz.make(conn, day, use_ai=llm.available()))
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


def run_work(conn, budget=50, ask=None, client=None, brief_ask=None):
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
    elif db.get_meta(conn, "seed_pos") == "done":
        # Local news sources from data/local_sources.txt, a few per run.
        from . import localnews
        added, skipped, left = localnews.run(conn, deadline=min(deadline - 30, time.time() + 25))
        if added or skipped:
            out["local_sources"] = f"{added} added, {skipped} skipped, {left} left"
    # English titles for new foreign-language local headlines (free
    # translation service, within its daily limit).
    from . import translate
    done = translate.fill_recent(conn, deadline=min(deadline - 60, time.time() + 30))
    if done:
        out["translated"] = done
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
    # Today's briefing first: drafted at once from the outlets' own words,
    # then rewritten by the AI writer in the first third of a long enough run.
    local_now = local_today()
    if local_now.hour >= 6:
        day = local_now.date().isoformat()
        if budget >= QUIZ_MIN_BUDGET:
            # Its own window from now (earlier steps may have used a while),
            # long enough for one round of calls, never past the run's end.
            window = max(budget / 3, briefing.CALL_SECONDS + 30)
            brief_deadline = min(time.time() + window, deadline - 60)
            out["briefing"] = briefing.make(conn, day, ask=brief_ask, deadline=brief_deadline)
            out["briefing_quiz"] = briefquiz.make(conn, day, ask=ask, deadline=brief_deadline,
                                                  use_ai=ask is not None or llm.available())
        elif briefing.draft(conn, day):
            out["briefing"] = "drafted (run too short for the AI writer)"
        if budget < QUIZ_MIN_BUDGET:
            out["briefing_quiz"] = briefquiz.make(conn, day, use_ai=False)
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
    sched.add_job(run_briefing, "cron", hour=6, minute=0, args=[db_path], id="briefing",
                  max_instances=1, coalesce=True, misfire_grace_time=12 * 3600)
    # Unwritten briefing stories (a failed or cut-off call) are tried again.
    sched.add_job(run_briefing, "cron", hour="7-20", minute=30, args=[db_path], id="briefing-retry",
                  max_instances=1, coalesce=True)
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
        sched.add_job(run_briefing, "date", run_date=now + timedelta(minutes=20),
                      args=[db_path], id="briefing-catchup")
    sched.start()
    log.info("scheduler started (tz=%s)", sched.timezone)
    return sched
