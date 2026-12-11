"""Back-fill the historical timeline with resumable batch jobs.

    python scripts/backfill.py sources                    # list sources
    python scripts/backfill.py create SOURCE [key=value ...]
    python scripts/backfill.py list
    python scripts/backfill.py log ID [N]
    python scripts/backfill.py run [ID ...]               # run pending jobs (all if none given)
    python scripts/backfill.py pause ID                   # stops after the current unit
    python scripts/backfill.py resume ID                  # mark pending again, then `run`
    python scripts/backfill.py cancel ID                  # stop a job for good

Examples:
    python scripts/backfill.py create curated
    python scripts/backfill.py create wikidata
    python scripts/backfill.py create wikipedia-years start_year=1800 end_year=1900
    python scripts/backfill.py create wikipedia-current-events start=2004-01
    python scripts/backfill.py create wayback min_gap_days=14
    python scripts/backfill.py create chronicling-america start=1865-01-01 end=1865-12-31 per_day=10
    python scripts/backfill.py create gdelt-articles start=20240101 end=20241231 every=8
    python scripts/backfill.py create gdelt-events start=1979-01-01 end=1990-12-31

Values that look like numbers or JSON lists are parsed (topics='["", "science"]').
`run` handles each job in its own thread (each source is a different host, each
with its own rate limit). Ctrl-C pauses every running job cleanly.
"""
import json
import logging
import os
import signal
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from feedsapp import db  # noqa: E402
from feedsapp.history import jobs  # noqa: E402


def parse_value(v):
    try:
        return json.loads(v)
    except ValueError:
        return v


def run_jobs(ids):
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *a: (print("\npausing after current units..."), stop.set()))
    signal.signal(signal.SIGTERM, lambda *a: stop.set())

    def worker(jid):
        c = db.connect()
        try:
            state = jobs.run(c, jid, stop)
            print(f"job {jid}: {state}")
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(j,)) for j in ids]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive():
            t.join(0.5)


def main(argv):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    conn = db.connect()
    db.init(conn)
    if not argv or argv[0] in ("-h", "--help"):
        sys.exit(__doc__)
    cmd, rest = argv[0], argv[1:]
    if cmd == "sources":
        for name, cls in jobs.registry().items():
            print(f"{name:28} {cls.description}")
    elif cmd == "create":
        params = dict((k, parse_value(v)) for k, v in (a.split("=", 1) for a in rest[1:]))
        print("created job", jobs.create(conn, rest[0], params))
    elif cmd == "list":
        for j in conn.execute("SELECT * FROM backfill_jobs ORDER BY id"):
            print(f"#{j['id']:<4} {j['source']:26} {j['state']:8} {j['cursor']}/{j['units_total']} units, "
                  f"{j['items_added']} items, {j['errors']} errors  {j['last_message']}")
    elif cmd == "log":
        n = int(rest[1]) if len(rest) > 1 else 30
        rows = conn.execute("SELECT * FROM backfill_log WHERE job_id=? ORDER BY id DESC LIMIT ?",
                            (int(rest[0]), n)).fetchall()
        for r in reversed(rows):
            print(r["ts"], r["message"])
    elif cmd == "pause":
        jobs.request_pause(conn, int(rest[0]))
    elif cmd == "cancel":
        jobs.set_state(conn, int(rest[0]), "cancelled")
    elif cmd == "resume":
        jobs.resume(conn, int(rest[0]))
    elif cmd == "run":
        ids = [int(x) for x in rest] or [r[0] for r in conn.execute(
            "SELECT id FROM backfill_jobs WHERE state IN ('pending','running') ORDER BY id")]
        # 'running' left over from a crash: take it over
        for i in ids:
            conn.execute("UPDATE backfill_jobs SET state='pending' WHERE id=? AND state='running'", (i,))
        conn.commit()
        run_jobs(ids)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
