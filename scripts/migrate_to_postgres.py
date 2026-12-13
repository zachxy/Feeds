"""Copy a SQLite database into PostgreSQL, for when it passes ~10 GB.

    createdb feeds
    python scripts/migrate_to_postgres.py postgresql://user@localhost/feeds
    # then set DATABASE_URL=postgresql://user@localhost/feeds in .env

Tables are copied in batches in dependency order, keeping ids; sequences are
moved past the copied ids. The SQLite file is only read.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from feedsapp import config, db  # noqa: E402

TABLES = ["meta", "feeds", "items", "quizzes", "questions", "submissions", "users", "user_feeds",
          "user_categories", "saved_views", "login_failures", "backfill_jobs", "backfill_log",
          "wayback_seen", "item_bodies"]
BATCH = 5000


def main(url, sqlite_path=None):
    src = db.connect(sqlite_path or config.database_path())
    db.init(src)
    dst = db.connect(url)
    db.init(dst)
    for t in TABLES:
        cols = [r[1] for r in src.execute(f"PRAGMA table_info({t})")]
        if dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]:  # table names come from TABLES  # nosec B608
            print(f"{t}: target not empty, skipped")
            continue
        sql = f"INSERT OR IGNORE INTO {t} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"
        cur = src.execute(f"SELECT {','.join(cols)} FROM {t}")  # table names come from TABLES  # nosec B608
        n = 0
        while True:
            rows = cur.fetchmany(BATCH)
            if not rows:
                break
            dst.executemany(sql, [tuple(r) for r in rows])
            dst.commit()
            n += len(rows)
            print(f"\r{t}: {n}", end="", flush=True)
        print(f"\r{t}: {n} rows")
        if "id" in cols:
            dst.execute(f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), "  # table names come from TABLES  # nosec B608
                        f"COALESCE((SELECT MAX(id) FROM {t}), 0) + 1, false)")
            dst.commit()
    print("done; set DATABASE_URL in .env to use PostgreSQL")


if __name__ == "__main__":
    if len(sys.argv) < 2 or not sys.argv[1].startswith("postgres"):
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
