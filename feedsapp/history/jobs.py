"""Resumable, pausable batch jobs.

A source splits its work into an ordered list of units (a feed, a day, a
file, a time window). A job remembers the index of the next unit, so it can
stop at any time and continue later. Pausing is a flag in the database that
the runner checks between units; Ctrl-C does the same.
"""
import json
import os
import logging
import threading
import time

from .. import db

log = logging.getLogger(__name__)
MAX_CONSECUTIVE_ERRORS = 20


def registry():
    from . import chronam, curated, gdelt, newspapers, wayback, wikidata, wikipedia
    return {s.name: s for s in (wayback.WaybackSource, gdelt.GdeltArticlesSource,
                                gdelt.GdeltEventsSource, wikipedia.PortalSource,
                                wikipedia.YearPagesSource, chronam.ChronAmSource,
                                wikidata.WikidataSource, curated.CuratedSource,
                                *newspapers.SOURCES)}


class Source:
    """Base class. Subclasses set name/description and implement plan/run_unit."""
    name = ""
    description = ""
    interval = 3.0          # seconds between requests to this source's host

    def __init__(self, params, client=None):
        self.params = params
        self.client = client

    def make_client(self):
        from ..polite import PoliteClient
        return PoliteClient(min_interval=float(self.params.get("interval", self.interval)),
                            respect_robots=False, timeout=60, max_bytes=50 * 1024 ** 2)

    def prepare(self, conn):
        """Called once when a job is created: fill in params needed for a
        deterministic plan (e.g. the list of feed ids)."""
        return self.params

    def plan(self, conn):
        """Deterministic list of unit ids (strings)."""
        raise NotImplementedError

    def run_unit(self, conn, unit):
        """Do one unit; return number of items added. Commit is done by the runner."""
        raise NotImplementedError


def create(conn, source, params=None):
    src_cls = registry()[source]
    src = src_cls(params or {})
    params = src.prepare(conn)
    t = db.now()
    jid = conn.execute(
        "INSERT INTO backfill_jobs (source, params, state, created_at, updated_at)"
        " VALUES (?,?,'pending',?,?) RETURNING id", (source, json.dumps(params), t, t)).fetchone()[0]
    conn.commit()
    return jid


def job_log(conn, job_id, message):
    log.info("job %s: %s", job_id, message)
    conn.execute("INSERT INTO backfill_log (job_id, ts, message) VALUES (?,?,?)",
                 (job_id, db.now(), message[:1000]))
    conn.execute("UPDATE backfill_jobs SET last_message=?, updated_at=? WHERE id=?",
                 (message[:300], db.now(), job_id))
    conn.commit()


def set_state(conn, job_id, state):
    conn.execute("UPDATE backfill_jobs SET state=?, updated_at=? WHERE id=?", (state, db.now(), job_id))
    conn.commit()


def request_pause(conn, job_id):
    row = conn.execute("SELECT state FROM backfill_jobs WHERE id=?", (job_id,)).fetchone()
    if row and row["state"] == "running":
        set_state(conn, job_id, "pausing")
    elif row and row["state"] in ("pending", "failed"):
        set_state(conn, job_id, "paused")


def resume(conn, job_id):
    conn.execute("UPDATE backfill_jobs SET state='pending', errors=0, updated_at=? WHERE id=?"
                 " AND state IN ('paused','failed','pausing')", (db.now(), job_id))
    conn.commit()


def max_db_mb():
    """Back-fills pause when the database reaches this size, so a hosted
    database's plan limit (e.g. Neon's free 0.5 GB) is never hit; a full
    database would also stop the site saving new headlines. 0 = no limit."""
    try:
        return int(os.environ.get("BACKFILL_MAX_DB_MB", "400"))
    except ValueError:
        return 400


def too_big(conn):
    limit = max_db_mb()
    if not limit or conn.dialect != "postgres":
        return False
    return db.size_bytes(conn) >= limit * 1024 * 1024


def run(conn, job_id, stop_event=None, client=None, log_every=25):
    """Run a job from its cursor until done, paused, stopped or failed.
    Returns the final state."""
    stop_event = stop_event or threading.Event()
    job = conn.execute("SELECT * FROM backfill_jobs WHERE id=?", (job_id,)).fetchone()
    if job["state"] not in ("pending", "running"):
        return job["state"]
    src = registry()[job["source"]](json.loads(job["params"]), client)
    if src.client is None:
        src.client = src.make_client()
    set_state(conn, job_id, "running")
    try:
        units = src.plan(conn)
    except Exception as e:
        conn.rollback()
        job_log(conn, job_id, f"planning failed: {e}")
        set_state(conn, job_id, "failed")
        return "failed"
    conn.execute("UPDATE backfill_jobs SET units_total=? WHERE id=?", (len(units), job_id))
    conn.commit()
    idx, errors, added_total = job["cursor"], 0, 0
    job_log(conn, job_id, f"starting at unit {idx} of {len(units)}")
    while idx < len(units):
        state = conn.execute("SELECT state FROM backfill_jobs WHERE id=?", (job_id,)).fetchone()[0]
        if state in ("cancelled", "paused") and not stop_event.is_set():
            job_log(conn, job_id, f"runner stopped at unit {idx}: job is {state}")
            return state
        if state == "pausing" or stop_event.is_set():
            set_state(conn, job_id, "paused")
            job_log(conn, job_id, f"paused at unit {idx} of {len(units)}")
            return "paused"
        if idx % 5 == 0 and too_big(conn):
            set_state(conn, job_id, "paused")
            job_log(conn, job_id, f"paused at unit {idx} of {len(units)}: the database has reached "
                    f"BACKFILL_MAX_DB_MB ({max_db_mb()} MB); raise it once there is room")
            return "paused"
        unit = units[idx]
        try:
            added = src.run_unit(conn, unit)
            conn.commit()
            errors = 0
        except Exception as e:  # a bad unit shouldn't stop the whole back-fill
            conn.rollback()
            added = 0
            errors += 1
            conn.execute("UPDATE backfill_jobs SET errors = errors + 1 WHERE id=?", (job_id,))
            job_log(conn, job_id, f"unit {unit} failed: {type(e).__name__}: {e}")
            if errors >= MAX_CONSECUTIVE_ERRORS:
                set_state(conn, job_id, "failed")
                job_log(conn, job_id, f"stopped after {errors} errors in a row; "
                        "resume once the cause is fixed")
                return "failed"
            if getattr(e, "retry_unit", False):
                time.sleep(min(60, 5 * errors))
                continue          # try the same unit again
        idx += 1
        added_total += added
        conn.execute("UPDATE backfill_jobs SET cursor=?, items_added = items_added + ?, updated_at=?"
                     " WHERE id=?", (idx, added, db.now(), job_id))
        conn.commit()
        if idx % log_every == 0 or idx == len(units):
            job_log(conn, job_id, f"unit {idx}/{len(units)} ({unit}): +{added}, {added_total} this run")
    set_state(conn, job_id, "done")
    job_log(conn, job_id, f"done: {added_total} items added this run")
    return "done"


class RetryUnit(Exception):
    """Raise for temporary failures (rate limited, 5xx) to retry the unit."""
    retry_unit = True


def check_response(resp):
    if resp.status_code == 429 or resp.status_code >= 500:
        raise RetryUnit(f"HTTP {resp.status_code}")
    return resp
