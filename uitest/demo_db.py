"""Build a demo SQLite database for the UI harness.

    python uitest/demo_db.py OUT.db

Synthetic, but shaped like real data: every category and item kind, satire,
non-English headlines, very long titles, dead feeds, history from the Big
Bang to today, a reader-view article, a daily quiz, a briefing and its quiz,
and a user account (demo / demo-password). Times are relative to now, so
"time ago" and "today" pages always have content.
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("AUTO_SEED", "0")

from feedsapp import accounts, briefing, db, hdate, items, quiz, reader  # noqa: E402

FEEDS = [
    # (key, title, site, category, lang, status)
    ("wire", "Global Wire Service", "https://wire.example.com", "news", "en", "ok"),
    ("herald", "The Morning Herald", "https://herald.example.com", "news", "en", "ok"),
    ("city", "Springfield City Desk", "https://city.example.com", "local", "en", "ok"),
    ("spoof", "The Daily Spoof", "https://spoof.example.com", "satire", "en", "ok"),
    ("lab", "Lab Notes Weekly", "https://lab.example.com", "science", "en", "ok"),
    ("byte", "Bytewise", "https://byte.example.com", "tech", "en", "ok"),
    ("ledger", "Market Ledger", "https://ledger.example.com", "business", "en", "ok"),
    ("pitch", "Pitchside", "https://pitch.example.com", "sports", "en", "ok"),
    ("op", "Second Thoughts", "https://op.example.com", "opinion", "en", "ok"),
    ("diario", "El Diario de Ejemplo", "https://diario.example.com", "news", "es", "ok"),
    ("zeitung", "Beispiel Zeitung", "https://zeitung.example.com", "news", "de", "ok"),
    ("gone", "A Feed That Stopped Answering", "https://gone.example.com", "other", "en", "dead"),
]

HEADLINES = [
    # (feed, minutes ago, title, summary)
    ("wire", 4, "Central bank holds interest rates steady for third straight meeting",
     "Policymakers kept the benchmark rate unchanged and signalled cuts could come next year."),
    ("herald", 9, "Central bank keeps rates on hold, hints at cuts in the new year",
     "The decision was widely expected by markets."),
    ("spoof", 12, "Area man confident he could land a plane after watching one video",
     "Local man, 34, says the hardest part is probably the radio."),
    ("lab", 18, "Astronomers spot water vapour around a planet 120 light-years away",
     "The finding comes from new infrared observations."),
    ("byte", 25, "New phone battery design promises two-day charge without extra weight",
     "Engineers say production could begin within two years."),
    ("pitch", 31, "United snatch late winner against Palace to move into the top four",
     "A header in stoppage time settled a scrappy match."),
    ("city", 40, "Springfield library extends weekend opening hours from January",
     "The council approved the change on Tuesday."),
    ("ledger", 52, "Shipping costs fall for the fourth month as port backlogs clear", ""),
    ("op", 63, "Why the four-day week deserves a fair trial", "A columnist argues the case."),
    ("diario", 70, "El Gobierno aprueba el nuevo plan de vivienda para jóvenes",
     "La medida incluye ayudas al alquiler."),
    ("zeitung", 85, "Bahn kündigt neuen Fahrplan mit mehr Verbindungen an",
     "Die Änderungen gelten ab Sonntag."),
    ("wire", 95, "Officials announce a sweeping, multi-year review of the national rail network, "
     "covering ticket prices, timetables, accessibility at small stations, rolling stock "
     "replacement and the long-delayed electrification of several rural lines in the north",
     "An unusually long headline, to check that lists wrap cleanly on small screens."),
    ("spoof", 110, "Nation's cats unveil five-year plan to sit on every keyboard", ""),
    ("pitch", 130, "Heisman Trophy finalists announced ahead of Saturday ceremony", ""),
    ("byte", 150, "Supercalifragilisticexpialidociousnessmanagementplatform raises seed round",
     "A single very long word, to check overflow."),
    ("herald", 170, "Storm warning issued for coastal areas this weekend", ""),
    ("lab", 200, "Ancient forest found preserved under glacial ice", ""),
    ("ledger", 240, "Retail sales rise more than expected in November", ""),
    ("city", 300, "Road closures planned for the winter parade", ""),
]

HISTORY = [
    # (source, kind, category, title, year, precision, month, day, uncertain, date_text)
    ("curated", "event", "science", "Big Bang", -13_787_000_000, "billion years", None, None, True,
     "13.787 ± 0.020 billion years ago"),
    ("curated", "event", "science", "Formation of Earth", -4_540_000_000, "billion years", None, None,
     True, "about 4.54 billion years ago"),
    ("curated", "event", "science", "Cretaceous–Paleogene extinction event", -66_000_000,
     "million years", None, None, False, ""),
    ("wikidata", "event", "other", "Construction of Stonehenge begins", -2999, "century", None, None,
     True, "c. 3000 BCE"),
    ("wikidata", "event", "other", "Battle of Marathon", -489, "year", None, None, False, ""),
    ("wikidata", "event", "other", "Fall of the Western Roman Empire", 476, "year", None, None, False, ""),
    ("wikipedia", "event", "other", "Magna Carta is sealed by King John", 1215, "day", 6, 15, False, ""),
    ("chronam", "archive", "news", "THE PRESIDENT'S INAUGURATION. Immense Crowds at the Capitol",
     1865, "day", 3, 4, False, ""),
    ("chronam", "archive", "news", "WAR DECLARED. Congress Acts Swiftly", 1917, "day", 4, 6, False, ""),
    ("wikipedia", "event", "science", "Apollo 11 lands on the Moon", 1969, "day", 7, 20, False, ""),
    ("wikipedia", "event", "tech", "The World Wide Web is opened to the public", 1991, "month", 8, None,
     False, ""),
]


def build(path):
    if os.path.exists(path):
        os.remove(path)
    conn = db.connect(path)
    db.init(conn)
    now = int(time.time())
    fids = {}
    for key, title, site, cat, lang, status in FEEDS:
        fid, _ = db.upsert_feed(conn, f"{site}/feed.xml", title=title, site_url=site,
                                category=cat, source_list="demo")
        conn.execute("UPDATE feeds SET lang = ?, status = ?, fail_count = ?, last_fetched_at = ?,"
                     " last_success_at = ?, last_item_at = ?, topic = '' WHERE id = ?",
                     (lang, status, 5 if status == "dead" else 0, now - 600,
                      None if status == "dead" else now - 600,
                      now - 40 * 86400 if status == "dead" else now - 900, fid))
        fids[key] = (fid, title, site, cat, lang)

    ids = {}
    for n, (key, mins, title, summary) in enumerate(HEADLINES):
        fid, name, site, cat, lang = fids[key]
        link = f"{site}/2026/story-{n}"
        items.add_headline_at(conn, ts=now - mins * 60, source="feed", category=cat, title=title,
                              link=link, summary=summary, source_name=name, feed_id=fid,
                              feed_lang=lang)
        ids[n] = conn.execute("SELECT id FROM items WHERE norm_url = ?",
                              (items.normalize_url(link),)).fetchone()[0]
    # Older filler so paging ("next") has something to page to.
    for n in range(130):
        key = ["wire", "herald", "city", "lab", "byte", "ledger", "pitch"][n % 7]
        fid, name, site, cat, lang = fids[key]
        items.add_headline_at(conn, ts=now - 6 * 3600 - n * 1800, source="feed", category=cat,
                              title=f"Earlier story number {n + 1} from {name}",
                              link=f"{site}/archive/{n}", source_name=name, feed_id=fid,
                              feed_lang=lang)
    for src, kind, cat, title, year, prec, month, day, unc, text in HISTORY:
        items.add(conn, source=src, kind=kind, category=cat, title=title, year=year,
                  precision=prec, month=month, day=day, uncertain=unc, date_text=text,
                  link=f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}",
                  uniq_key=f"demo:{title}", source_name={"curated": "curated list",
                  "wikidata": "Wikidata", "wikipedia": "Wikipedia",
                  "chronam": "Chronicling America"}[src], lang="en")
    # Something on today's month and day in an earlier year, for /onthisday.
    t = time.localtime()
    items.add(conn, source="wikipedia", kind="event", category="other",
              title="A notable event that happened on this day long ago", year=1950,
              precision="day", month=t.tm_mon, day=t.tm_mday,
              link="https://en.wikipedia.org/wiki/Main_Page", uniq_key="demo:otd",
              source_name="Wikipedia", lang="en")

    # A full-text article for the reader view.
    reader.store(conn, ids[3], [
        {"t": "p", "x": "Astronomers using a new infrared instrument have detected water vapour "
                        "in the atmosphere of a planet orbiting a nearby star."},
        {"t": "h", "x": "How it was found"},
        {"t": "p", "x": "The team watched the planet pass in front of its star and measured "
                        "which colours of light were absorbed. " * 3},
        {"t": "q", "x": "This is the clearest signal we have seen from a planet this small."},
        {"t": "li", "x": "Distance: about 120 light-years."},
        {"t": "li", "x": "Size: roughly twice the width of Earth."},
    ], "feed")

    # Today's news quiz.
    today = time.strftime("%Y-%m-%d")
    qid, _, _ = quiz.ensure_quiz(conn, "daily", "", today)
    src = [{"title": HEADLINES[0][2], "link": "https://wire.example.com/2026/story-0",
            "source": "Global Wire Service"},
           {"title": HEADLINES[1][2], "link": "https://herald.example.com/2026/story-1",
            "source": "The Morning Herald"}]
    quiz._store_questions(conn, qid, [
        {"question": "What did the central bank do with interest rates at its latest meeting?",
         "options": ["Raised them", "Held them steady", "Cut them sharply", "Scrapped its target"],
         "answer_index": 1, "explanation": "It kept the benchmark rate unchanged for a third meeting.",
         "sources": src},
        {"question": "From when will Springfield library open for longer at weekends?",
         "options": ["Next week", "January", "Spring", "Next summer"], "answer_index": 1,
         "explanation": "The longer weekend hours start in January.",
         "sources": [{"title": HEADLINES[6][2], "link": "https://city.example.com/2026/story-6",
                      "source": "Springfield City Desk"}]},
        {"question": "How far away is the planet where water vapour was spotted?",
         "options": ["12 light-years", "120 light-years", "1,200 light-years", "4 light-years"],
         "answer_index": 1, "explanation": "The planet is about 120 light-years away.",
         "sources": [{"title": HEADLINES[3][2], "link": "https://lab.example.com/2026/story-3",
                      "source": "Lab Notes Weekly"}]},
    ])
    conn.execute("UPDATE quizzes SET status = 'ready' WHERE id = ?", (qid,))

    # Today's briefing and its quiz.
    briefing.save(conn, today, {
        "title": "Your daily briefing",
        "intro": "The stories covered by the most outlets in the past day and a half.",
        "note": "Satire and opinion are never used.",
        "sections": [
            {"heading": "Need to know", "kind": "need", "stories": [
                {"title": "Central bank holds rates, hints at cuts.",
                 "paragraphs": ["Rates stay where they are for a third meeting in a row. "
                                "Officials said cuts could come in the new year if prices keep easing."],
                 "bullets": ["Markets had expected the decision.", "The next meeting is in six weeks."],
                 "sources": [ids[0], ids[1]]},
                {"title": "Storm warning for the coast this weekend.",
                 "paragraphs": ["Forecasters expect strong winds on Saturday night."],
                 "sources": [ids[15]]},
            ]},
            {"heading": "Small talk", "kind": "talk", "stories": [
                {"key": "Sports", "title": "United's late winner against Palace.",
                 "paragraphs": ["A stoppage-time header moved United into the top four. Their captain "
                                "is out for three weeks with a hamstring injury."],
                 "say": "Did you see United nick it right at the end against Palace?",
                 "sources": [ids[5]]},
                {"key": "Tech", "title": "A phone battery that lasts two days.",
                 "paragraphs": ["Engineers say it adds no weight; production is two years away."],
                 "say": "Apparently two-day phone batteries are about two years off.",
                 "sources": [ids[4]]},
            ]},
        ]}, made_by="hand")
    bq, _, _ = quiz.ensure_quiz(conn, "briefing", "", today)
    quiz._store_questions(conn, bq, [
        {"question": "Fill in the blank: _____ snatch late winner against Palace",
         "options": ["United", "City", "Rovers", "Albion"], "answer_index": 0,
         "explanation": "United won with a stoppage-time header.",
         "sources": [{"title": HEADLINES[5][2], "link": "https://pitch.example.com/2026/story-5",
                      "source": "Pitchside"}]},
    ])
    conn.execute("UPDATE quizzes SET status = 'ready' WHERE id = ?", (bq,))
    db.set_meta(conn, f"quiz_made:{bq}", "cloze")

    # The local outlet covers Southlake, so the local pages have something to show.
    conn.execute("UPDATE feeds SET areas = ',southlake,' WHERE category = 'local'")
    accounts.create_user(conn, "demo", "demo-password")
    conn.execute("INSERT INTO submissions (url, created_at) VALUES (?, ?)",
                 ("https://example.org/feed", now))
    conn.commit()
    conn.close()
    return {"items": len(HEADLINES) + 130 + len(HISTORY) + 1, "reader_item": ids[3],
            "satire_feed": fids["spoof"][0], "dead_feed": fids["gone"][0], "today": today}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    print(json.dumps(build(sys.argv[1])))
