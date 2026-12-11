"""Run a job once, for cron or by hand:  python scripts/run_jobs.py fetch|quiz [YYYY-MM-DD]"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from feedsapp import db, fetcher, quiz  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
if len(sys.argv) < 2 or sys.argv[1] not in ("fetch", "quiz"):
    sys.exit(__doc__)
conn = db.connect()
db.init(conn)
if sys.argv[1] == "fetch":
    fetcher.fetch_all(conn)
else:
    from datetime import date
    d = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else date.today()
    print("news quiz id:", quiz.generate(conn, d.isoformat()))
    print("this-day-in-history quiz id:", quiz.generate_onthisday(conn, d))
