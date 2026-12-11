"""Back-fill job runner (pause / resume / retry / fail) and the v1 -> v2 schema upgrade."""
import json
import sqlite3
import threading

import pytest

from feedsapp import db, items
from feedsapp.history import jobs


class CountSource(jobs.Source):
    """Adds one event per unit; behaviour is steered by class attributes."""
    name = "count"
    fail_units = set()
    flaky = {}          # unit -> number of RetryUnit errors to raise first
    pause_after = None
    calls = []

    def plan(self, conn):
        return [str(i) for i in range(int(self.params.get("n", 10)))]

    def run_unit(self, conn, unit):
        CountSource.calls.append(unit)
        if unit in self.fail_units:
            raise ValueError("bad unit")
        if CountSource.flaky.get(unit):
            CountSource.flaky[unit] -= 1
            raise jobs.RetryUnit("HTTP 503")
        items.add(conn, source="curated", kind="event", category="other", title=f"Event number {unit}",
                  year=1000 + int(unit), precision="year", uniq_key=f"count:{unit}")
        if self.pause_after == unit:
            jobs.request_pause(conn, self.params["job"])
        return 1


@pytest.fixture(autouse=True)
def fake_registry(monkeypatch):
    CountSource.fail_units, CountSource.flaky, CountSource.pause_after = set(), {}, None
    CountSource.calls = []
    monkeypatch.setattr(jobs, "registry", lambda: {"count": CountSource})
    monkeypatch.setattr(jobs.time, "sleep", lambda s: None)


def new_job(conn, **params):
    jid = jobs.create(conn, "count", params)
    conn.execute("UPDATE backfill_jobs SET params = ? WHERE id = ?", (json.dumps({**params, "job": jid}), jid))
    conn.commit()
    return jid


def job(conn, jid):
    return conn.execute("SELECT * FROM backfill_jobs WHERE id = ?", (jid,)).fetchone()


def count(conn):
    return conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]


def test_runs_to_done_and_logs(conn):
    jid = new_job(conn, n=10)
    assert jobs.run(conn, jid, client=object(), log_every=3) == "done"
    j = job(conn, jid)
    assert (j["cursor"], j["units_total"], j["items_added"], j["state"]) == (10, 10, 10, "done")
    assert count(conn) == 10
    msgs = [r[0] for r in conn.execute("SELECT message FROM backfill_log WHERE job_id = ? ORDER BY id", (jid,))]
    assert msgs[0].startswith("starting at unit 0") and msgs[-1].startswith("done")
    assert any("unit 3/10" in m for m in msgs)


def test_pause_and_resume_from_cursor(conn):
    jid = new_job(conn, n=10)
    CountSource.pause_after = "3"
    assert jobs.run(conn, jid, client=object()) == "paused"
    assert job(conn, jid)["cursor"] == 4 and count(conn) == 4
    assert jobs.run(conn, jid, client=object()) == "paused"     # still paused until resumed
    CountSource.pause_after = None
    jobs.resume(conn, jid)
    CountSource.calls = []
    assert jobs.run(conn, jid, client=object()) == "done"
    assert CountSource.calls[0] == "4"                           # picked up where it stopped
    assert count(conn) == 10


def test_stop_event_pauses(conn):
    jid = new_job(conn, n=5)
    ev = threading.Event()
    ev.set()
    assert jobs.run(conn, jid, ev, client=object()) == "paused"
    assert job(conn, jid)["cursor"] == 0


def test_retry_then_skip_bad_units(conn):
    jid = new_job(conn, n=6)
    CountSource.flaky = {"1": 2}
    CountSource.fail_units = {"4"}
    assert jobs.run(conn, jid, client=object()) == "done"
    assert CountSource.calls.count("1") == 3       # retried twice, then worked
    assert CountSource.calls.count("4") == 1       # plain errors skip the unit
    assert count(conn) == 5


def test_fails_after_many_errors_in_a_row(conn):
    jid = new_job(conn, n=30)
    CountSource.fail_units = {str(i) for i in range(2, 30)}
    assert jobs.run(conn, jid, client=object()) == "failed"
    j = job(conn, jid)
    assert j["cursor"] == 2 + jobs.MAX_CONSECUTIVE_ERRORS - 1 and "errors in a row" in j["last_message"]
    CountSource.fail_units = set()
    jobs.resume(conn, jid)
    assert jobs.run(conn, jid, client=object()) == "done"


def test_idempotent_rerun(conn):
    a = new_job(conn, n=5)
    jobs.run(conn, a, client=object())
    b = new_job(conn, n=5)
    jobs.run(conn, b, client=object())
    assert count(conn) == 5 and job(conn, b)["items_added"] == 5   # attempts counted, rows deduped


V1_SCHEMA = """
CREATE TABLE feeds (id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE, title TEXT, category TEXT);
CREATE TABLE items (
    id INTEGER PRIMARY KEY, feed_id INTEGER NOT NULL REFERENCES feeds(id) ON DELETE CASCADE,
    title TEXT NOT NULL, link TEXT NOT NULL, norm_url TEXT NOT NULL UNIQUE, title_key TEXT NOT NULL,
    host TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', published_at INTEGER NOT NULL,
    fetched_at INTEGER NOT NULL);
CREATE INDEX idx_items_published ON items(published_at);
CREATE TABLE quizzes (id INTEGER PRIMARY KEY, quiz_date TEXT NOT NULL UNIQUE, created_at INTEGER NOT NULL);
CREATE TABLE questions (
    id INTEGER PRIMARY KEY, quiz_id INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, question TEXT NOT NULL, options_json TEXT NOT NULL,
    answer_index INTEGER NOT NULL, explanation TEXT NOT NULL, sources_json TEXT NOT NULL);
INSERT INTO feeds VALUES (1, 'https://n.example/rss', 'N', 'news');
INSERT INTO items VALUES (7, 1, 'Old headline', 'https://n.example/a', 'n.example/a', 'old headline',
                          'n.example', 'sum', 1700000000, 1700000100);
INSERT INTO quizzes VALUES (3, '2024-01-02', 1704153600);
INSERT INTO questions VALUES (1, 3, 0, 'Q?', '["a","b","c","d"]', 0, 'E.', '[]');
"""


def test_migrate_v1(tmp_path):
    path = str(tmp_path / "v1.db")
    raw = sqlite3.connect(path)
    raw.executescript(V1_SCHEMA)
    raw.commit()
    raw.close()
    conn = db.connect(path)
    db.init(conn)
    r = conn.execute("SELECT * FROM items WHERE id = 7").fetchone()
    assert (r["source"], r["kind"], r["category"], r["year"], r["month"], r["day"], r["precision"]) == \
        ("feed", "headline", "news", 2023, 11, 14, "second")
    q = conn.execute("SELECT kind, quiz_date, status FROM quizzes WHERE id = 3").fetchone()
    assert tuple(q) == ("daily", "2024-01-02", "ready")
    # foreign keys still point at the real tables
    for table in ("questions", "items"):
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
        assert "_v1" not in sql
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.execute("INSERT INTO questions (quiz_id, position, question, options_json, answer_index,"
                 " explanation, sources_json) VALUES (3, 1, 'Q2?', '[]', 0, '', '[]')")
    conn.execute("DELETE FROM quizzes WHERE id = 3")
    assert conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'idx_items_published'").fetchone() is None \
        or "sort_key" in [c[1] for c in conn.execute("PRAGMA table_info(items)")]
    conn.close()
