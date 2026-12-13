"""Fetch due feeds, store new items, track failures."""
import logging
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import requests

from . import db, items as items_mod, lang as langs, reader, topics
from .dedupe import host_of, normalize_url
from .parse import parse_feed
from .polite import PoliteClient, RobotsDisallowed

log = logging.getLogger(__name__)

DEAD_AFTER = 5                 # consecutive failures
DEAD_RETRY = 7 * 24 * 3600     # retry dead feeds weekly
MAX_ITEMS_PER_FETCH = 100
_write_lock = threading.Lock()


MIN_AGE = 25 * 60   # a feed is due again 25 minutes after its last fetch


def due_feeds(conn, now=None):
    """Feeds to fetch, least recently fetched first, so a run that stops
    early (see fetch_all's deadline) is finished by the next one."""
    now = now or db.now()
    return conn.execute(
        "SELECT * FROM feeds WHERE "
        "(status = 'ok' AND (last_fetched_at IS NULL OR last_fetched_at <= ?)) "
        "OR (status = 'dead' AND (last_fetched_at IS NULL OR last_fetched_at <= ?)) "
        "ORDER BY COALESCE(last_fetched_at, 0), id", (now - MIN_AGE, now - DEAD_RETRY)).fetchall()


def store_items(conn, feed_id, items, source="feed", date_text=""):
    """Insert a feed's items, skipping duplicates. Returns number inserted.
    Items are never deleted: the timeline keeps everything."""
    feed = conn.execute("SELECT title, url, description, category, lang, topic FROM feeds WHERE id = ?",
                        (feed_id,)).fetchone()
    feed_topic = feed["topic"]
    if feed_topic is None:
        feed_topic = topics.for_feed(feed["title"], feed["url"], feed["description"])
        conn.execute("UPDATE feeds SET topic = ? WHERE id = ?", (feed_topic, feed_id))
    added = 0
    for it in items[:MAX_ITEMS_PER_FETCH]:
        added += items_mod.add_headline_at(
            conn, ts=it["published_at"], dated=it.get("dated", True),
            date_text="" if it.get("dated", True) else date_text,
            source=source, category=feed["category"], title=it["title"], link=it["link"],
            summary=it["summary"], source_name=feed["title"], feed_id=feed_id,
            feed_lang=feed["lang"] or "",
            topic=topics.for_item(it["title"], it["summary"], it["link"], it.get("tags"), feed_topic))
        if it.get("content"):
            # The publisher's own full text from the feed, for the reader view.
            row = conn.execute("SELECT id FROM items WHERE uniq_key = ?",
                               (normalize_url(it["link"])[:1000],)).fetchone()
            if row:
                reader.store_feed_content(conn, row[0], it["content"], it["link"], source)
    return added


def record_failure(conn, feed, error, now=None):
    now = now or db.now()
    fails = feed["fail_count"] + 1
    status = "dead" if fails >= DEAD_AFTER else feed["status"]
    conn.execute("UPDATE feeds SET fail_count=?, status=?, last_error=?, last_fetched_at=? WHERE id=?",
                 (fails, status, str(error)[:300], now, feed["id"]))
    conn.commit()


def record_success(conn, feed, etag="", last_modified="", meta=None, now=None):
    now = now or db.now()
    meta = meta or {}
    conn.execute(
        "UPDATE feeds SET fail_count=0, status='ok', last_error='', last_fetched_at=?,"
        " last_success_at=?, etag=?, last_modified=?,"
        " title=CASE WHEN title='' THEN ? ELSE title END,"
        " site_url=CASE WHEN site_url='' THEN ? ELSE site_url END,"
        " description=CASE WHEN description='' THEN ? ELSE description END,"
        " last_item_at=(SELECT MAX(published_at) FROM items WHERE feed_id=?) WHERE id=?",
        (now, now, etag or "", last_modified or "", meta.get("title", ""),
         meta.get("site_url", ""), meta.get("description", ""), feed["id"], feed["id"]))
    declared = langs.normalize(meta.get("lang", ""))
    if declared:
        conn.execute("UPDATE feeds SET lang = ? WHERE id = ? AND lang <> ?", (declared, feed["id"], declared))
        # Items whose headline didn't show their language take the feed's.
        conn.execute("UPDATE items SET lang = ? WHERE feed_id = ? AND lang = ?",
                     (declared, feed["id"], langs.UNKNOWN))
    conn.commit()


def fetch_one(conn, client, feed):
    headers = {}
    if feed["etag"]:
        headers["If-None-Match"] = feed["etag"]
    if feed["last_modified"]:
        headers["If-Modified-Since"] = feed["last_modified"]
    try:
        resp = client.get(feed["url"], headers=headers)
    except RobotsDisallowed:
        with _write_lock:
            record_failure(conn, feed, "disallowed by robots.txt")
        return 0
    except (requests.RequestException, IOError) as e:
        with _write_lock:
            record_failure(conn, feed, e)
        return 0
    if resp.status_code == 304:
        with _write_lock:
            record_success(conn, feed, feed["etag"], feed["last_modified"])
        return 0
    if resp.status_code != 200:
        with _write_lock:
            record_failure(conn, feed, f"HTTP {resp.status_code}")
        return 0
    try:
        meta, items = parse_feed(resp.content)
    except ValueError as e:
        with _write_lock:
            record_failure(conn, feed, e)
        return 0
    with _write_lock:
        added = store_items(conn, feed["id"], items, date_text="undated in feed; time of fetch")
        record_success(conn, feed, resp.headers.get("ETag", ""),
                       resp.headers.get("Last-Modified", ""), meta)
    return added


FEED_MARGIN = 55


def fetch_all(conn=None, client=None, workers=8, deadline=None, now=None):
    """Fetch every due feed. Hosts run in parallel; each host's feeds run in
    sequence through the client's per-host rate limit. With a deadline (unix
    time), no new feed is started in its last FEED_MARGIN seconds (a feed can
    wait out its host's rate limit, then read robots.txt and the feed itself);
    the rest stay due."""
    own = conn is None
    conn = conn or db.connect()
    client = client or PoliteClient()
    by_host = defaultdict(list)
    for f in due_feeds(conn, now):
        by_host[host_of(f["url"])].append(f)

    def run_host(feeds):
        total = 0
        for f in feeds:
            if deadline and time.time() > deadline - FEED_MARGIN:
                break
            try:
                total += fetch_one(conn, client, f)
            except Exception:  # keep the job alive whatever one feed does
                log.exception("fetch failed for %s", f["url"])
                with _write_lock:
                    conn.rollback()
        return total

    with ThreadPoolExecutor(max_workers=workers) as pool:
        added = sum(pool.map(run_host, by_host.values()))
    log.info("fetched %d feeds on %d hosts, %d new items",
             sum(len(v) for v in by_host.values()), len(by_host), added)
    if own:
        conn.close()
    return added
