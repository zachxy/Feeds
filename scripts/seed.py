"""Seed the database from public feed lists.

    python scripts/seed.py                 # everything, from GitHub + Wikipedia
    python scripts/seed.py --source-dir D  # read local clones in D instead of GitHub
    python scripts/seed.py --no-llm        # keyword guesses instead of Claude
    python scripts/seed.py --satire-file attardo.txt

Sources:
  plenaryapp/awesome-rss-feeds  OPML, CC0; folder names are its categories
  f-ewald/news_rss              "Name_Section;url" lines; the section is its category
  scripting/feedsForJournalists OPML with no categories -> guessed, flagged for review
  satire                        data/satire_sites.txt, the live Wikipedia list if
                                reachable, and any --satire-file; feeds are found
                                with discover() and always labeled satire
"""
import argparse
import logging
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from feedsapp import categorize, db, discover, opml  # noqa: E402
from feedsapp.dedupe import host_of, site_of  # noqa: E402
from feedsapp.polite import PoliteClient  # noqa: E402

log = logging.getLogger("seed")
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


def seed_satire(conn, client, extra_files=(), use_wikipedia=True):
    sites = list(categorize.load_satire_sites())
    if use_wikipedia:
        sites += [(u, "") for u in wikipedia_satire_urls(client)]
    for f in extra_files:
        sites += read_list_file(f)
    seen, todo = set(), []
    for url, name in sites:
        s = site_of(url if "://" in url else "https://" + url)
        if s and s not in seen:
            seen.add(s)
            todo.append((url, name))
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
            # A feed already imported under another label is corrected to satire.
            conn.execute("UPDATE feeds SET category='satire', category_source='list', needs_review=0"
                         " WHERE url = ?", (feed_url,))
            conn.execute("UPDATE items SET category='satire' WHERE feed_id ="
                         " (SELECT id FROM feeds WHERE url = ?)", (feed_url,))
            conn.commit()
            added += created
    log.info("satire: %d new feeds", added)
    return added


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source-dir", help="folder with local clones of the three GitHub repos")
    ap.add_argument("--no-llm", action="store_true", help="guess categories with keywords, not Claude")
    ap.add_argument("--skip-satire", action="store_true", help="skip satire feed discovery")
    ap.add_argument("--no-wikipedia", action="store_true", help="don't fetch the live Wikipedia list")
    ap.add_argument("--satire-file", action="append", default=[],
                    help="extra satire list: one site URL per line, optional tab + name")
    ap.add_argument("--db", help="database path (default from .env)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    conn = db.connect(args.db)
    db.init(conn)
    list_client = PoliteClient(min_interval=1.0)   # static files on GitHub's CDN
    crawl_client = PoliteClient()                  # 10 s per host, robots.txt
    src = Source(list_client, args.source_dir)
    guess = not args.no_llm
    if not args.skip_satire:  # first, so satire sites are known before other lists
        seed_satire(conn, crawl_client, args.satire_file, not args.no_wikipedia)
    for step in (seed_awesome, seed_news_rss, seed_journalists):
        try:
            step(conn, src, guess)
        except Exception as e:
            log.error("%s failed: %s", step.__name__, e)
    n = conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0]
    r = conn.execute("SELECT COUNT(*) FROM feeds WHERE needs_review = 1").fetchone()[0]
    print(f"{n} feeds in database, {r} with guessed categories awaiting review "
          f"(python scripts/review.py)")


if __name__ == "__main__":
    main()
