"""Background jobs: fetch every 30 minutes, quiz daily at 6:00 local time."""
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler

from . import config, db, fetcher, quiz

log = logging.getLogger(__name__)


def run_fetch(db_path=None):
    conn = db.connect(db_path)
    try:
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
