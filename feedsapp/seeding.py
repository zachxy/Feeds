"""Importing the public feed lists: the three GitHub lists, the satire list
and the approved full-text publishers. Used by scripts/seed.py and, on a fresh
deploy with an empty database, by the scheduled work (jobs.auto_seed)."""
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from . import categorize, db, discover, licensed, opml
from .dedupe import host_of, site_of

log = logging.getLogger("feeds.seed")
RAW = "https://raw.githubusercontent.com"

AWESOME_RECOMMENDED = [
    "Android", "Android Development", "Animal & Wildlife", "Apple", "Architecture",
    "Beauty", "Books", "Business & Economy", "Cars", "Chess", "Cricket", "Cryptocurrency",
    "Cyber security", "DIY", "Environment", "Fashion", "Food", "Football", "Funny",
    "Gaming", "History", "Interior design", "iOS Development", "Memes", "Movies", "Music",
    "Nature", "News", "Personal finance", "Photography", "Programming", "Science", "Space",
    "Sports", "Startups", "Tech", "Television", "Tennis", "Travel", "UI - UX",
    "Web Development",
]
AWESOME_COUNTRIES = [
    "Australia", "Bangladesh", "Brazil", "Canada", "France", "Germany",
    "Hong Kong SAR China", "India", "Indonesia", "Iran", "Ireland", "Italy", "Japan",
    "Mexico", "Myanmar (Burma)", "Nigeria", "Pakistan", "Philippines", "Poland", "Russia",
    "South Africa", "Spain", "Ukraine", "United Kingdom", "United States",
]
WIKI_SATIRE = ("https://en.wikipedia.org/w/index.php?title=List_of_satirical_news_websites"
               "&action=raw")


class Source:
    """Reads a file either from a local clone or from raw.githubusercontent.com."""

    def __init__(self, client, source_dir=None):
        self.client, self.dir = client, source_dir

    def read(self, repo, path):
        if self.dir:
            local = os.path.join(self.dir, repo.split("/")[1], path)
            if not os.path.exists(local):  # case-insensitive repo dir names
                cands = [d for d in os.listdir(self.dir) if d.lower() == repo.split("/")[1].lower()]
                local = os.path.join(self.dir, cands[0], path) if cands else local
            with open(local, encoding="utf-8") as fh:
                return fh.read()
        r = self.client.get(f"{RAW}/{repo}/master/{quote(path)}")
        r.raise_for_status()
        return r.content.decode("utf-8")


def seed_awesome(conn, src, guess):
    total = 0
    for name in AWESOME_RECOMMENDED:
        try:
            text = src.read("plenaryapp/awesome-rss-feeds", f"recommended/with_category/{name}.opml")
            total += opml.import_opml(conn, text, "awesome-rss-feeds", guess=guess)
        except Exception as e:
            log.warning("awesome %s: %s", name, e)
    for country in AWESOME_COUNTRIES:
        try:
            text = src.read("plenaryapp/awesome-rss-feeds", f"countries/with_category/{country}.opml")
            # Country folders hold each country's main news outlets.
            total += opml.import_opml(conn, text, "awesome-rss-feeds", category="news",
                                      region=country, guess=guess)
        except Exception as e:
            log.warning("awesome %s: %s", country, e)
    log.info("awesome-rss-feeds: %d new feeds", total)
    return total


def parse_news_rss(text):
    out = []
    for line in text.splitlines():
        name, sep, url = line.strip().partition(";")
        if sep and url.startswith("http"):
            out.append({"url": url.strip(), "title": name.replace("_", " "),
                        "label": name, "site_url": "", "description": ""})
    return out


def seed_news_rss(conn, src, guess):
    text = src.read("f-ewald/news_rss", "feed_list.txt")
    n = opml.import_entries(conn, parse_news_rss(text), "news_rss", guess=guess)
    log.info("news_rss: %d new feeds", n)
    return n


def seed_journalists(conn, src, guess):
    text = src.read("scripting/feedsForJournalists", "list.opml")
    n = opml.import_opml(conn, text, "feedsForJournalists", guess=guess)
    log.info("feedsForJournalists: %d new feeds", n)
    return n


def wikipedia_satire_urls(client):
    """Site URLs from the wikitext of Wikipedia's list. Best effort."""
    try:
        r = client.get(WIKI_SATIRE)
        r.raise_for_status()
    except Exception as e:
        log.warning("could not read Wikipedia satire list (%s); using bundled list only", e)
        return []
    text = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", r.text, flags=re.S | re.I)
    urls = re.findall(r"\{\{\s*url\s*\|\s*([^|}\s]+)", text, flags=re.I)
    urls += re.findall(r"\[(https?://[^\s\]]+)", text)
    out = []
    for u in urls:
        if not u.startswith("http"):
            u = "https://" + u
        if any(bad in host_of(u) for bad in ("wikipedia.org", "wikimedia.org", "archive.org",
                                             "doi.org", "google.", "youtube.", "twitter.", "facebook.")):
            continue
        out.append(u)
    return list(dict.fromkeys(out))


def read_list_file(path):
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                url, _, name = line.partition("\t")
                out.append((url.strip(), name.strip()))
    return out


def satire_targets(client=None, extra_files=(), use_wikipedia=True):
    """[(site_url, name)] from the bundled list, the live Wikipedia list and
    any extra files, one per site."""
    sites = list(categorize.load_satire_sites())
    if use_wikipedia and client is not None:
        sites += [(u, "") for u in wikipedia_satire_urls(client)]
    for f in extra_files:
        sites += read_list_file(f)
    seen, todo = set(), []
    for url, name in sites:
        s = site_of(url if "://" in url else "https://" + url)
        if s and s not in seen:
            seen.add(s)
            todo.append((url, name))
    return todo


def add_satire_site(conn, client, url, name=""):
    """Find one satire site's feed and add it, labeled satire. Returns 1 if new."""
    feed_url, meta = discover.discover(client, url)
    if not feed_url:
        log.warning("satire: no feed found for %s", url)
        return 0
    _, created = db.upsert_feed(conn, feed_url, name or meta.get("title", ""),
                                meta.get("site_url") or url, meta.get("description", ""),
                                "satire", "list", 0, "satire")
    # A feed already imported under another label is corrected to satire.
    conn.execute("UPDATE feeds SET category='satire', category_source='list', needs_review=0"
                 " WHERE url = ?", (feed_url,))
    conn.execute("UPDATE items SET category='satire' WHERE feed_id ="
                 " (SELECT id FROM feeds WHERE url = ?)", (feed_url,))
    conn.commit()
    return int(created)


def seed_satire(conn, client, extra_files=(), use_wikipedia=True):
    todo = satire_targets(client, extra_files, use_wikipedia)
    log.info("satire: discovering feeds for %d sites (this takes a while)", len(todo))

    def one(pair):
        url, name = pair
        feed_url, meta = discover.discover(client, url)
        return url, name, feed_url, meta

    added = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        for url, name, feed_url, meta in pool.map(one, todo):
            if not feed_url:
                log.warning("satire: no feed found for %s", url)
                continue
            _, created = db.upsert_feed(conn, feed_url, name or meta.get("title", ""),
                                        meta.get("site_url") or url, meta.get("description", ""),
                                        "satire", "list", 0, "satire")
            conn.execute("UPDATE feeds SET category='satire', category_source='list', needs_review=0"
                         " WHERE url = ?", (feed_url,))
            conn.execute("UPDATE items SET category='satire' WHERE feed_id ="
                         " (SELECT id FROM feeds WHERE url = ?)", (feed_url,))
            conn.commit()
            added += created
    log.info("satire: %d new feeds", added)
    return added


def seed_licensed(conn, client=None):
    """Feeds of publishers whose licence lets Feeds show whole articles
    (feedsapp/licensed.py). A known feed URL is used as is; otherwise the
    feed is found on the site."""
    added = 0
    for s in licensed.enabled_sources():
        for feed_url in s.get("feeds") or []:
            _, created = db.upsert_feed(conn, feed_url, s["name"], s["site"], s.get("about", ""),
                                        s["category"], "list", 0, "approved-sources")
            added += created
        if not s.get("feeds") and client is not None:
            feed_url, meta = discover.discover(client, s["site"])
            if feed_url:
                _, created = db.upsert_feed(conn, feed_url, s["name"], s["site"], s.get("about", ""),
                                            s["category"], "list", 0, "approved-sources")
                added += created
            else:
                log.warning("approved sources: no feed found for %s", s["site"])
        conn.commit()
    log.info("approved sources: %d new feeds", added)
    return added


# ------------------------------------------------------------ auto seeding

def seed_steps():
    """The whole seed as small steps, so a host that allows only short runs
    (Vercel) can work through it over several scheduled runs."""
    # Satire feeds are found last because finding each one is slow; feeds
    # from known satire sites are labeled satire on import anyway.
    steps = [("licensed", "")]
    steps += [("awesome", n) for n in AWESOME_RECOMMENDED]
    steps += [("awesome-country", c) for c in AWESOME_COUNTRIES]
    steps += [("news_rss", ""), ("journalists", "")]
    steps += [("satire", u + "\t" + n) for u, n in satire_targets(use_wikipedia=False)]
    return steps


def run_seed_step(conn, step, list_client, crawl_client):
    kind, arg = step
    src = Source(list_client)
    repo = "plenaryapp/awesome-rss-feeds"
    if kind == "licensed":
        return seed_licensed(conn, crawl_client)
    if kind == "satire":
        url, _, name = arg.partition("\t")
        return add_satire_site(conn, crawl_client, url, name)
    if kind == "awesome":
        text = src.read(repo, f"recommended/with_category/{arg}.opml")
        return opml.import_opml(conn, text, "awesome-rss-feeds", guess=False)
    if kind == "awesome-country":
        text = src.read(repo, f"countries/with_category/{arg}.opml")
        return opml.import_opml(conn, text, "awesome-rss-feeds", category="news", region=arg, guess=False)
    if kind == "news_rss":
        return seed_news_rss(conn, src, False)
    if kind == "journalists":
        return seed_journalists(conn, src, False)
    raise ValueError(kind)


APPROVED_VERSION = "1"     # raise when feedsapp/licensed.py gains sources


def auto_seed(conn, deadline, list_client=None, crawl_client=None):
    """Seed an empty database a few steps at a time (meta key seed_pos).
    Starts only when there are no feeds; once finished it never runs again.
    Categories with no list label get keyword guesses, flagged for review.
    Returns a short status string, or None when there is nothing to do."""
    import time
    if os.environ.get("AUTO_SEED", "1").lower() in ("0", "false", "no", "off"):
        return None
    pos = db.get_meta(conn, "seed_pos", "")
    if pos == "done":
        # A database seeded before the approved list existed (or before it
        # last grew) gets the approved feeds with known URLs once.
        if db.get_meta(conn, "approved_sources_seeded") != APPROVED_VERSION:
            n = seed_licensed(conn)
            db.set_meta(conn, "approved_sources_seeded", APPROVED_VERSION)
            conn.commit()
            return f"added {n} approved-source feeds"
        return None
    if pos == "":
        if conn.execute("SELECT 1 FROM feeds LIMIT 1").fetchone():
            db.set_meta(conn, "seed_pos", "done")      # seeded by hand already
            conn.commit()
            return None
        pos = "0"
    from .polite import PoliteClient
    list_client = list_client or PoliteClient(min_interval=1.0)
    crawl_client = crawl_client or PoliteClient(timeout=10)
    steps = seed_steps()
    i, added = int(pos), 0
    while i < len(steps) and time.time() < deadline - 25:
        try:
            added += run_seed_step(conn, steps[i], list_client, crawl_client) or 0
        except Exception as e:
            log.warning("seed step %s failed: %s", steps[i], e)
        i += 1
        db.set_meta(conn, "seed_pos", str(i) if i < len(steps) else "done")
        if i == 1:
            db.set_meta(conn, "approved_sources_seeded", APPROVED_VERSION)
        conn.commit()
    return f"{i}/{len(steps)} steps, {added} new feeds" if i < len(steps) else f"done, {added} new feeds"
