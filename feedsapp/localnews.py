"""Importing the local news list (data/local_sources.txt) and tagging each
source with its areas. Run by the scheduled work a few sources at a time
(so it needs no computer of yours), or all at once by scripts/seed_local.py.
Each source is tried once per version of the list file; editing the file
makes the importer look at the new or changed lines on its next run."""
import hashlib
import logging
import os
import time

import requests

from . import areas, db, discover
from .parse import parse_feed
from .polite import RobotsDisallowed

log = logging.getLogger("feeds.local")
LIST = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "local_sources.txt")


def read_list(path=LIST):
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 3:
                continue
            keys = [k.strip() for k in parts[0].split(",") if areas.valid(k.strip())]
            if not keys:
                log.warning("local list: no known area in %r", line)
                continue
            out.append({"areas": keys, "name": parts[1], "site": parts[2],
                        "feeds": parts[3].split() if len(parts) > 3 else []})
    return out


def _key(entry):
    raw = "|".join([",".join(entry["areas"]), entry["name"], entry["site"], " ".join(entry["feeds"])])
    return "local:" + hashlib.sha1(raw.encode(), usedforsecurity=False).hexdigest()[:16]


def find_feed(client, entry):
    """(feed url, meta) for a list entry, or (None, reason)."""
    for url in entry["feeds"]:
        try:
            r = client.get(url)
            if r.status_code == 200:
                meta, items = parse_feed(r.content)
                if items:
                    return r.url, meta
        except RobotsDisallowed:
            return None, "robots.txt forbids it"
        except (requests.RequestException, IOError, ValueError):
            pass
    url, meta = discover.discover(client, entry["site"])
    return (url, meta) if url else (None, "no feed found")


def add(conn, entry, url, meta):
    """Store or update the feed: category local, areas merged in."""
    row = conn.execute("SELECT id, areas, category FROM feeds WHERE url = ?", (url,)).fetchone()
    if row:
        fid = row["id"]
        keys = areas.unpack(row["areas"]) + [k for k in entry["areas"] if k not in areas.unpack(row["areas"])]
        cat = row["category"] if row["category"] == "satire" else areas.category_for(entry["areas"])
        conn.execute("UPDATE feeds SET areas = ?, category = ?, needs_review = 0 WHERE id = ?",
                     (areas.pack(keys), cat, fid))
    else:
        fid, _ = db.upsert_feed(conn, url, title=entry["name"] or (meta or {}).get("title", ""),
                                site_url=(meta or {}).get("site_url") or entry["site"],
                                description=(meta or {}).get("description", ""), category=areas.category_for(entry["areas"]),
                                category_source="list", source_list="local")
        conn.execute("UPDATE feeds SET areas = ? WHERE id = ?", (areas.pack(entry["areas"]), fid))
    conn.commit()
    return fid


# National outlets already imported from the country folders of the
# awesome-rss-feeds list (feeds.region) count as that country's news.
COUNTRY_AREAS = {"France": "fr"}


def tag_country_feeds(conn):
    n = 0
    for region, key in COUNTRY_AREAS.items():
        n += conn.execute("UPDATE feeds SET areas = ? WHERE region = ? AND areas = ''",
                          (areas.pack([key]), region)).rowcount or 0
    conn.commit()
    return n


def run(conn, client=None, deadline=None, entries=None):
    """Import list entries not yet tried. Returns (added, skipped, left)."""
    if db.get_meta(conn, "country_areas_tagged") != "1":
        tag_country_feeds(conn)
        db.set_meta(conn, "country_areas_tagged", "1")
        conn.commit()
    if os.environ.get("AUTO_SEED", "1").lower() in ("0", "false", "no", "off") and entries is None:
        return 0, 0, 0
    entries = read_list() if entries is None else entries
    todo = [e for e in entries if db.get_meta(conn, _key(e)) is None]
    if not todo:
        return 0, 0, 0
    if client is None:
        from .polite import PoliteClient
        # A short wait per host: each site gets only a handful of requests, once.
        client = PoliteClient(min_interval=2.0, timeout=8)
    added = skipped = 0
    for e in todo:
        if deadline and time.time() > deadline:
            break
        try:
            url, meta = find_feed(client, e)
        except Exception as ex:          # one bad site must not stop the rest
            url, meta = None, f"error: {ex}"[:200]
        if url:
            fid = add(conn, e, url, meta)
            db.set_meta(conn, _key(e), f"ok {fid} {url}"[:500])
            added += 1
        else:
            db.set_meta(conn, _key(e), f"skipped: {meta}")
            skipped += 1
        conn.commit()
        log.info("local %s: %s", e["name"], url or meta)
    left = sum(1 for e in entries if db.get_meta(conn, _key(e)) is None)
    return added, skipped, left


def report(conn, entries=None):
    """[(entry, status text or None)] for the status page and the script."""
    entries = read_list() if entries is None else entries
    return [(e, db.get_meta(conn, _key(e))) for e in entries]
