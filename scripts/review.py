"""Review queue: suggested feeds and guessed categories.

    python scripts/review.py                      # list everything waiting
    python scripts/review.py approve 12 [news]    # add submission 12 (discover its feed)
    python scripts/review.py reject 12
    python scripts/review.py label 345 satire     # set feed 345's category, mark reviewed
    python scripts/review.py ok 345               # accept feed 345's guessed category
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from feedsapp import categorize, config, db, discover  # noqa: E402
from feedsapp.polite import PoliteClient  # noqa: E402


def show(conn):
    print("pending submissions:")
    for r in conn.execute("SELECT * FROM submissions WHERE status='pending' ORDER BY id"):
        print(f"  #{r['id']}  {r['url']}  {r['note']}")
    print("feeds with guessed categories:")
    for r in conn.execute("SELECT * FROM feeds WHERE needs_review=1 ORDER BY id"):
        print(f"  feed {r['id']}  [{r['category']}?]  {r['title']}  {r['url']}")


def main(argv):
    conn = db.connect()
    db.init(conn)
    if not argv:
        return show(conn)
    cmd, ident = argv[0], int(argv[1])
    if cmd == "reject":
        conn.execute("UPDATE submissions SET status='rejected' WHERE id=?", (ident,))
    elif cmd == "approve":
        sub = conn.execute("SELECT * FROM submissions WHERE id=?", (ident,)).fetchone()
        feed_url, meta = discover.discover(PoliteClient(), sub["url"])
        if not feed_url:
            sys.exit(f"no feed found at {sub['url']}")
        from feedsapp.dedupe import site_of
        if site_of(feed_url) in categorize.satire_domains(conn):
            cat, src, review = "satire", "list", 0
        elif len(argv) > 2:
            cat, src, review = argv[2], "manual", 0
        else:
            cat, src = categorize.guess(meta.get("title", ""), meta.get("description", ""), feed_url)
            review = 1
        db.upsert_feed(conn, feed_url, meta.get("title", ""), meta.get("site_url", ""),
                       meta.get("description", ""), cat, src, review, "submission")
        conn.execute("UPDATE submissions SET status='approved' WHERE id=?", (ident,))
        print(f"added {feed_url} as {cat}{'?' if review else ''}")
    elif cmd == "label":
        if argv[2] not in config.CATEGORIES:
            sys.exit(f"category must be one of {config.CATEGORIES}")
        conn.execute("UPDATE feeds SET category=?, category_source='manual', needs_review=0 WHERE id=?",
                     (argv[2], ident))
        # Items carry their own category; keep the feed's items in step.
        conn.execute("UPDATE items SET category=? WHERE feed_id=?", (argv[2], ident))
    elif cmd == "ok":
        conn.execute("UPDATE feeds SET needs_review=0 WHERE id=?", (ident,))
    else:
        sys.exit(__doc__)
    conn.commit()


if __name__ == "__main__":
    main(sys.argv[1:])
