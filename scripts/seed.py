"""Seed the database from public feed lists.

    python scripts/seed.py                 # everything, from GitHub + Wikipedia
    python scripts/seed.py --source-dir D  # read local clones in D instead of GitHub
    python scripts/seed.py --no-llm        # keyword guesses instead of Claude
    python scripts/seed.py --satire-file attardo.txt
    python scripts/seed.py --only-approved # just the approved full-text publishers

Sources:
  plenaryapp/awesome-rss-feeds  OPML, CC0; folder names are its categories
  f-ewald/news_rss              "Name_Section;url" lines; the section is its category
  scripting/feedsForJournalists OPML with no categories -> guessed, flagged for review
  approved sources              publishers whose licence allows showing whole
                                articles (feedsapp/licensed.py)
  satire                        data/satire_sites.txt, the live Wikipedia list if
                                reachable, and any --satire-file; feeds are found
                                with discover() and always labeled satire
"""
import argparse
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from feedsapp import db  # noqa: E402
from feedsapp.polite import PoliteClient  # noqa: E402
from feedsapp.seeding import (Source, seed_awesome, seed_journalists, seed_licensed,  # noqa: E402
                              seed_news_rss, seed_satire)

log = logging.getLogger("seed")

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source-dir", help="folder with local clones of the three GitHub repos")
    ap.add_argument("--no-llm", action="store_true", help="guess categories with keywords, not Claude")
    ap.add_argument("--skip-satire", action="store_true", help="skip satire feed discovery")
    ap.add_argument("--no-wikipedia", action="store_true", help="don't fetch the live Wikipedia list")
    ap.add_argument("--satire-file", action="append", default=[],
                    help="extra satire list: one site URL per line, optional tab + name")
    ap.add_argument("--only-approved", action="store_true",
                    help="only add the approved full-text publishers' feeds")
    ap.add_argument("--db", help="database path (default from .env)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    conn = db.connect(args.db)
    db.init(conn)
    list_client = PoliteClient(min_interval=1.0)   # static files on GitHub's CDN
    crawl_client = PoliteClient()                  # 10 s per host, robots.txt
    src = Source(list_client, args.source_dir)
    guess = not args.no_llm
    if args.only_approved:
        print(seed_licensed(conn, crawl_client), "new approved-source feeds")
        return
    if not args.skip_satire:  # first, so satire sites are known before other lists
        seed_satire(conn, crawl_client, args.satire_file, not args.no_wikipedia)
    seed_licensed(conn, crawl_client)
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
