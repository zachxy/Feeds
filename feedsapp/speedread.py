"""Turn lists of headlines into segments for the speed reader (read.html).

A segment is {"section", "title", "text", "link", "meta", "satire"}. The
reader shows one word of "text" at a time, "section" groups segments for
the section links, and "link" is the in-app article page the reader can
stop and open.
"""
import time

from . import hdate

CHUNK = 20   # random / best-match lists have no time order: sections of 20


def _ordinal(n):
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def section_for(row, now):
    """A coarse 'when' label that stays the same for neighbouring items in a
    time-sorted list: recent hours for fresh headlines, then decades,
    centuries and deep time."""
    ts = row["published_at"] if row["precision"] == "second" else None
    if ts:
        age = now - ts
        for limit, label in ((3600, "last hour"), (6 * 3600, "1–6 hours ago"), (86400, "6–24 hours ago"),
                             (2 * 86400, "yesterday"), (7 * 86400, "this week"), (31 * 86400, "this month")):
            if 0 <= age < limit:
                return label
        if age < 0:
            return "coming up"
    y = row["year"]
    if y is None:
        return "undated"
    if y >= hdate.current_year():
        return "this year" if y == hdate.current_year() else "coming up"
    if y >= 1900:
        return f"{y // 10 * 10}s"
    if y >= 1:
        return f"{_ordinal((y - 1) // 100 + 1)} century"
    if y > -10000:
        bce = 1 - y                       # astronomical year 0 is 1 BCE
        return f"{_ordinal((bce - 1) // 100 + 1)} century BCE"
    if y > -3_000_000:
        return "prehistory"
    return "deep time"


def headline_segments(rows, sort, when, kinds, first_number=1, now=None):
    """Segments for a page of list rows (gap notes already left out)."""
    now = now or int(time.time())
    out = []
    for n, r in enumerate(rows):
        if sort in ("random", "best"):
            lo = first_number + n // CHUNK * CHUNK
            section = f"headlines {lo}–{lo + CHUNK - 1}"
        else:
            section = section_for(r, now)
        satire = r["category"] == "satire"
        source = r["feed_title"] or r["source_name"] or ""
        meta = " · ".join(x for x in (f"[{kinds.get(r['kind'], r['kind'])}]", source, "" if satire else f"[{r['category']}]",
                                       when(r)) if x)
        title = (r["title"] or "").strip() or "(untitled)"
        out.append({"section": section, "title": title, "text": ("[satire] " if satire else "") + title,
                    "link": f"/i/{r['id']}", "meta": meta, "satire": satire})
    return out
