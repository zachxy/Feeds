"""Import the local news list now: python scripts/seed_local.py [--status]

Looks up each source in data/local_sources.txt that hasn't been tried yet,
adds its feed as a "local" source tagged with its areas, and prints what
happened. The scheduled work does the same a few sources per run; this
does them all at once. --status only prints what has been tried so far.
--retry tries the skipped ones again."""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from feedsapp import config, db, localnews  # noqa: E402


def main(argv):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    conn = db.connect(config.database_url())
    db.init(conn)
    if "--retry" in argv:
        for e, st in localnews.report(conn):
            if st and st.startswith("skipped"):
                conn.execute("DELETE FROM meta WHERE key = ?", (localnews._key(e),))
        conn.commit()
    if "--status" not in argv:
        added, skipped, left = localnews.run(conn, entries=localnews.read_list())
        print(f"\n{added} added, {skipped} skipped, {left} not tried yet\n")
    for e, st in localnews.report(conn):
        print(f"{e['name']:<55} {','.join(e['areas']):<30} {st or 'not tried yet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
