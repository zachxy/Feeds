"""Daily briefings (/today), written by hand for now.

    python scripts/briefing.py load data/briefings/2026-12-13.json   # date from the file name
    python scripts/briefing.py load FILE --date 2026-12-13
    python scripts/briefing.py make [2026-12-13]     # pick today's stories now (and AI-write them if set up)
    python scripts/briefing.py list
    python scripts/briefing.py delete 2026-12-13

See feedsapp/briefing.py for the file's shape. Sources may be item ids or
text from a headline's title; text that matches nothing is reported.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from feedsapp import briefing, db  # noqa: E402


def main(argv):
    conn = db.connect()
    db.init(conn)
    if not argv or argv[0] == "list":
        for d in briefing.dates(conn, 1000):
            print(d)
        return 0
    if argv[0] == "load" and len(argv) >= 2:
        path = argv[1]
        day = argv[argv.index("--date") + 1] if "--date" in argv else os.path.basename(path).split(".")[0]
        with open(path, encoding="utf-8") as f:
            content = json.load(f)
        missing = briefing.save(conn, day, content)
        print(f"saved the briefing for {day}")
        for m in missing:
            print(f"  source not found: {m}")
        return 0
    if argv[0] == "make":
        from feedsapp.jobs import local_today
        day = argv[1] if len(argv) > 1 else local_today().date().isoformat()
        from feedsapp import briefquiz, llm
        print(day, briefing.make(conn, day))
        print("quiz:", briefquiz.make(conn, day, use_ai=llm.available()))
        return 0
    if argv[0] == "delete" and len(argv) == 2:
        conn.execute("DELETE FROM briefings WHERE brief_date = ?", (argv[1],))
        conn.commit()
        print(f"deleted {argv[1]}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
