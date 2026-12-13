"""Adding items to the timeline, from any source."""
import time
from datetime import timedelta

from . import hdate, lang as langs, topics
from .dedupe import host_of, is_duplicate, normalize_url, site_of, title_key
from .parse import clean_text, truncate

SOURCES = {
    "feed": "feeds",            # our own fetches
    "wayback": "wayback",       # Internet Archive snapshots of feeds
    "gdelt": "gdelt",
    "wikipedia": "wikipedia",
    "chronam": "chronicling america",
    "wikidata": "wikidata",
    "curated": "curated",
    "trove": "trove",                 # National Library of Australia
    "digitalnz": "papers past",       # National Library of New Zealand, via DigitalNZ
    "gallica": "gallica",             # Bibliothèque nationale de France
    "europeana": "europeana",
    "oni": "state newspaper archives",       # US state sites on Open ONI
    "veridian": "state digital newspapers",  # US state sites on Veridian
    "iarchive": "internet archive",
}
KINDS = {"headline": "headline", "event": "event", "archive": "archive page"}
TITLE_WINDOW = timedelta(days=3)


def add(conn, *, source, kind, category, title, year, precision, link="", summary="",
        source_name="", feed_id=None, month=None, day=None, seconds=None, uncertain=False,
        date_text="", published_at=None, uniq_key=None, dedupe_title=False, lang="", feed_lang="",
        topic=None):
    """Insert one item unless it is a duplicate. Returns True if inserted.

    Headlines are keyed by normalized URL, so the same article from our
    fetcher, the Wayback Machine and GDELT is stored once. Events and archive
    pages pass their own uniq_key. With dedupe_title, a near-identical title
    from the same site within 3 days also counts as a duplicate.
    """
    title = truncate(clean_text(title), 500)
    if not title:
        return False
    assert source in SOURCES and kind in KINDS and precision in hdate.PRECISIONS
    norm = normalize_url(link) if link else ""
    uniq = uniq_key or norm
    if not uniq:
        return False
    if dedupe_title and published_at is not None and link:
        lo = _ts_key(published_at - TITLE_WINDOW.total_seconds())
        hi = _ts_key(published_at + TITLE_WINDOW.total_seconds())
        if is_duplicate(conn, norm, title, site_of(link), lo, hi):
            return False
    lang = langs.normalize(lang) or langs.for_item(source, title, summary, feed_lang)
    if topic is None:
        topic = topics.from_text(f"{title} {summary}") if kind != "headline" else \
            topics.for_item(title, summary, link)
    cur = conn.execute(
        "INSERT OR IGNORE INTO items (feed_id, source, kind, category, title, link, norm_url,"
        " uniq_key, title_key, host, source_name, summary, year, month, day, seconds, precision,"
        " uncertain, date_text, sort_key, published_at, fetched_at, lang, topic)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (feed_id, source, kind, category, title, link, norm, uniq[:1000], title_key(title),
         host_of(link) if link else "", source_name[:200], truncate(clean_text(summary)),
         int(year), month, day, seconds, precision, 1 if uncertain else 0, date_text[:200],
         hdate.sort_key(year, month, day, seconds), published_at, int(time.time()), lang, topic))
    return cur.rowcount == 1


def _ts_key(ts):
    y, m, d, s = hdate.from_unix(max(0, int(ts)))
    return hdate.sort_key(y, m, d, s)


def add_headline_at(conn, *, ts, dated=True, date_text="", **kw):
    """A headline with a unix timestamp. Undated items (feeds without dates)
    get day precision and the uncertain flag."""
    y, m, d, s = hdate.from_unix(ts)
    return add(conn, year=y, month=m, day=d, seconds=s if dated else None,
               precision="second" if dated else "day", uncertain=not dated,
               date_text=date_text, published_at=int(ts), kind="headline",
               dedupe_title=True, **kw)
