"""GDELT Project: article metadata (2015 on) and event records (1979 on).

Articles come from GDELT 2.0 Global Knowledge Graph files, listed in
http://data.gdeltproject.org/gdeltv2/masterfilelist.txt ("size md5 url" per
line; one *.gkg.csv.zip every 15 minutes). Only the URL, page title, date and
source name are stored.

Events before 2015 come from GDELT 1.0 event files: yearly 1979-2005, monthly
2006-01..2013-03, daily from 2013-04-01. Event rows have no headline, so the
title is built from the record: actors and the CAMEO event type. Columns are
read by position as documented in the GDELT codebooks; check them against the
current codebooks before a large back-fill.
"""
import csv
import heapq
import io
import os
import re
import tempfile
import zipfile
from datetime import date, timedelta

from .. import config, hdate, items
from .jobs import RetryUnit, Source, check_response

MASTER = "http://data.gdeltproject.org/gdeltv2/masterfilelist.txt"
EVENTS_BASE = "http://data.gdeltproject.org/events/"
GDELT2_START = date(2015, 2, 19)
CACHE_DIR = os.path.join(config.BASE_DIR, "data", "cache")

# GKG 2.1 columns
GKG_DATE, GKG_COLLECTION, GKG_SOURCE, GKG_URL = 1, 2, 3, 4
# GDELT 1.0 event columns
EV_ID, EV_DATE, EV_ACTOR1, EV_ACTOR2, EV_ROOT_FLAG, EV_CODE, EV_ROOT = 0, 1, 6, 16, 25, 26, 28
EV_MENTIONS, EV_SOURCES, EV_ARTICLES, EV_ACTION_GEO = 31, 32, 33, 50

CAMEO_ROOTS = {
    "01": "made a public statement", "02": "appealed", "03": "expressed intent to cooperate",
    "04": "consulted", "05": "engaged in diplomatic cooperation",
    "06": "engaged in material cooperation", "07": "provided aid", "08": "yielded",
    "09": "investigated", "10": "made demands", "11": "disapproved", "12": "rejected",
    "13": "threatened", "14": "protested", "15": "exhibited military posture",
    "16": "reduced relations", "17": "coerced", "18": "assaulted", "19": "fought",
    "20": "used unconventional mass violence",
}
_TITLE = re.compile(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>", re.S)
csv.field_size_limit(2 ** 31 - 1)


def _rows(raw_bytes):
    """Tab-separated rows from a zip archive's first member."""
    with zipfile.ZipFile(io.BytesIO(raw_bytes) if isinstance(raw_bytes, bytes) else raw_bytes) as z:
        with z.open(z.namelist()[0]) as fh:
            text = io.TextIOWrapper(fh, encoding="utf-8", errors="replace", newline="")
            yield from csv.reader(text, delimiter="\t", quoting=csv.QUOTE_NONE)


def parse_master_list(text, start, end, every=1):
    """GKG file URLs between dates (YYYYMMDD strings, inclusive), keeping
    every Nth file."""
    urls = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 3 or not parts[2].endswith(".gkg.csv.zip"):
            continue
        stamp = parts[2].rsplit("/", 1)[-1][:8]
        if start <= stamp <= end:
            urls.append(parts[2])
    urls.sort()
    return urls[::max(1, every)]


def gkg_articles(rows, per_file):
    """(unix_ts, url, title, source_name) for web articles that have a title."""
    out = []
    for r in rows:
        if len(r) < 6 or r[GKG_COLLECTION] != "1":
            continue
        m = _TITLE.search(r[-1])
        if not m or not r[GKG_URL].startswith("http"):
            continue
        title = m.group(1).strip()
        d = r[GKG_DATE]
        try:
            ts = hdate.to_unix(int(d[:4]), int(d[4:6]), int(d[6:8]),
                               int(d[8:10]) * 3600 + int(d[10:12]) * 60 + int(d[12:14]))
        except (ValueError, IndexError):
            continue
        out.append((ts, r[GKG_URL], title, r[GKG_SOURCE]))
        if len(out) >= per_file:
            break
    return out


def event_title(r):
    a1 = (r[EV_ACTOR1] or "").title()
    a2 = (r[EV_ACTOR2] or "").title()
    verb = CAMEO_ROOTS.get(r[EV_ROOT].zfill(2), "acted")
    s = f"{a1 or 'Unidentified actor'} {verb}"
    if a2:
        s += f" toward {a2}" if r[EV_ROOT].zfill(2) not in ("19", "18") else f" against {a2}"
    if len(r) > EV_ACTION_GEO and r[EV_ACTION_GEO]:
        s += f" ({r[EV_ACTION_GEO]})"
    return s


def top_events(rows, min_articles, per_file):
    """Root events with enough coverage, most-reported first. Streams the rows
    and keeps a bounded heap, so a multi-million-row yearly file is fine."""
    heap = []  # (articles, -id) smallest first
    for r in rows:
        if len(r) <= EV_ARTICLES or r[EV_ROOT_FLAG] != "1" or not r[EV_ACTOR1]:
            continue
        try:
            n, eid = int(r[EV_ARTICLES]), int(r[EV_ID])
        except ValueError:
            continue
        if n < min_articles:
            continue
        entry = (n, -eid, r)
        if len(heap) < per_file:
            heapq.heappush(heap, entry)
        elif entry[:2] > heap[0][:2]:
            heapq.heapreplace(heap, entry)
    return [r for _, _, r in sorted(heap, key=lambda e: (-e[0], -e[1]))]


def event_files(start, end):
    """GDELT 1.0 event file names covering [start, end] (date objects)."""
    names = []
    for y in range(max(1979, start.year), min(2005, end.year) + 1):
        names.append(f"{y}.zip")
    d = date(max(2006, start.year), 1, 1)
    while d <= min(end, date(2013, 3, 31)):
        if d >= date(start.year, start.month, 1):
            names.append(f"{d:%Y%m}.zip")
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    d = max(start, date(2013, 4, 1))
    while d <= min(end, GDELT2_START - timedelta(days=1)):
        names.append(f"{d:%Y%m%d}.export.CSV.zip")
        d += timedelta(days=1)
    return names


class _GdeltBase(Source):
    interval = 2.0

    def fetch_zip(self, url, consume):
        """Download a zip to a temp file and return consume(row_iterator),
        or None if the file doesn't exist."""
        os.makedirs(CACHE_DIR, exist_ok=True)
        fd, path = tempfile.mkstemp(suffix=".zip", dir=CACHE_DIR)
        os.close(fd)
        try:
            status = self.client.download(url, path)
            if status == 404:
                return None
            if status == 429 or status >= 500:
                raise RetryUnit(f"HTTP {status}")
            if status != 200:
                raise IOError(f"HTTP {status}")
            with open(path, "rb") as fh:
                return consume(_rows(fh))
        finally:
            os.unlink(path)


class GdeltArticlesSource(_GdeltBase):
    name = "gdelt-articles"
    description = "news article titles/URLs from GDELT 2.0 GKG files (2015 on)"

    def prepare(self, conn):
        p = self.params
        p.setdefault("start", "20150219")
        p.setdefault("end", date.today().strftime("%Y%m%d"))
        p.setdefault("every", 4)         # one 15-minute file per hour
        p.setdefault("per_file", 250)
        return p

    def plan(self, conn):
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = os.path.join(CACHE_DIR, "gdelt_masterfilelist.txt")
        if not os.path.exists(path):
            r = check_response(self.client.get(MASTER))
            r.raise_for_status()
            with open(path, "wb") as fh:
                fh.write(r.content)
        with open(path, encoding="utf-8", errors="replace") as fh:
            return parse_master_list(fh.read(), self.params["start"], self.params["end"],
                                     int(self.params["every"]))

    def make_client(self):
        c = super().make_client()
        c.max_bytes = 1024 ** 3   # master list is large
        return c

    def run_unit(self, conn, url):
        found = self.fetch_zip(url, lambda rows: gkg_articles(rows, int(self.params["per_file"])))
        if found is None:
            return 0
        added = 0
        for ts, link, title, source_name in found:
            added += items.add_headline_at(
                conn, ts=ts, source="gdelt", category="news", title=title, link=link,
                source_name=source_name, date_text="time GDELT saw the article")
        return added


class GdeltEventsSource(_GdeltBase):
    name = "gdelt-events"
    description = "most-covered event records from GDELT 1.0 (1979 to Feb 2015)"

    def prepare(self, conn):
        p = self.params
        p.setdefault("start", "1979-01-01")
        p.setdefault("end", "2015-02-18")
        p.setdefault("min_articles", 10)
        p.setdefault("per_file", 300)
        return p

    def plan(self, conn):
        return event_files(date.fromisoformat(self.params["start"]),
                           date.fromisoformat(self.params["end"]))

    def run_unit(self, conn, name):
        per = int(self.params["per_file"])
        if not name.endswith(".export.CSV.zip"):  # yearly/monthly files cover more days
            per *= 30 if len(name) == len("200601.zip") else 365
        found = self.fetch_zip(EVENTS_BASE + name,
                               lambda rows: top_events(rows, int(self.params["min_articles"]), per))
        if found is None:
            return 0
        added = 0
        for r in found:
            d = r[EV_DATE]
            try:
                y, m, dd = int(d[:4]), int(d[4:6]), int(d[6:8])
            except (ValueError, IndexError):
                continue
            url = r[-1] if r[-1].startswith("http") else ""
            added += items.add(
                conn, source="gdelt", kind="event", category="news", title=event_title(r),
                link=url, source_name="GDELT event record", year=y, month=m or None,
                day=dd or None, precision="day" if dd else ("month" if m else "year"),
                summary=f"CAMEO code {r[EV_CODE]}; {r[EV_ARTICLES]} articles, "
                        f"{r[EV_SOURCES]} sources",
                uniq_key=f"gdelt:event:{r[EV_ID]}")
        return added
