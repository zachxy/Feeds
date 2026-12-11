"""Library of Congress: Chronicling America digitized newspaper pages.

Public domain scans of US newspapers (the collection has been described as
covering 1756-1963; check https://www.loc.gov/collections/chronicling-america/
for current coverage). Each item is one front page: newspaper name, a short
OCR snippet, and a link to the page scan.

Two API shapes are understood, because the service has been moving:
  loc     https://www.loc.gov/collections/chronicling-america/?fo=json&dates=...
  legacy  https://chroniclingamerica.loc.gov/search/pages/results/?format=json&...
Choose with the job parameter "api" (default loc). Field names are read
defensively; check a live response before a large back-fill.
"""
import re
from datetime import date, timedelta
from urllib.parse import urlencode

from .. import items
from ..parse import clean_text, truncate
from .jobs import Source, check_response

LOC = "https://www.loc.gov/collections/chronicling-america/"
LEGACY = "https://chroniclingamerica.loc.gov/search/pages/results/"
LEGACY_BASE = "https://chroniclingamerica.loc.gov"


def query_url(api, d, per_day):
    if api == "legacy":
        s = d.strftime("%m/%d/%Y")
        return LEGACY + "?" + urlencode({"dateFilterType": "range", "date1": s, "date2": s,
                                         "sequence": 1, "rows": per_day, "format": "json"})
    s = d.isoformat()
    return LOC + "?" + urlencode({"fo": "json", "dates": f"{s}/{s}", "c": per_day, "sp": 1,
                                  "fa": "partof:chronicling america"})


def _first(v):
    if isinstance(v, list):
        return v[0] if v else ""
    return v or ""


def _page_number(r, link):
    for k in ("sequence", "page", "number_page"):
        if r.get(k):
            try:
                return int(_first(r[k]))
            except (TypeError, ValueError):
                pass
    m = re.search(r"(?:seq-|[?&]sp=)(\d+)", link or "")
    return int(m.group(1)) if m else None


def _date(v):
    v = str(_first(v))
    m = re.match(r"(\d{4})-?(\d{2})-?(\d{2})", v)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def parse_results(data):
    """-> list of {date, paper, link, snippet, page} from either API shape."""
    rows = data.get("results") or data.get("items") or []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        ymd = _date(r.get("date"))
        if not ymd:
            continue
        link = r.get("url") or r.get("id") or ""
        if isinstance(link, list):
            link = link[0] if link else ""
        if link.startswith("/"):
            link = LEGACY_BASE + link
        if not link.startswith("http"):
            continue
        paper = clean_text(_first(r.get("partof_title")) or _first(r.get("newspaper_title"))
                           or _first(r.get("title")) or "Newspaper")
        paper = re.sub(r"\s*\[(volume|issue)\].*$", "", paper).rstrip(" .")
        snippet = r.get("ocr_eng") or r.get("full_text") or r.get("description") or ""
        if isinstance(snippet, list):
            snippet = " ".join(str(x) for x in snippet)
        out.append({"date": ymd, "paper": paper, "link": link,
                    "snippet": truncate(clean_text(snippet)), "page": _page_number(r, link)})
    return out


class ChronAmSource(Source):
    name = "chronicling-america"
    description = "front pages of digitized US newspapers, one unit per day"
    interval = 4.0

    def prepare(self, conn):
        p = self.params
        p.setdefault("start", "1756-01-01")
        p.setdefault("end", "1963-12-31")
        p.setdefault("per_day", 20)
        p.setdefault("api", "loc")
        return p

    def plan(self, conn):
        d, end = date.fromisoformat(self.params["start"]), date.fromisoformat(self.params["end"])
        units = []
        while d <= end:
            units.append(d.isoformat())
            d += timedelta(days=1)
        return units

    def run_unit(self, conn, unit):
        d = date.fromisoformat(unit)
        r = check_response(self.client.get(query_url(self.params["api"], d, int(self.params["per_day"]))))
        if r.status_code == 404:
            return 0
        r.raise_for_status()
        added = 0
        for p in parse_results(r.json()):
            y, m, dd = p["date"]
            title = p["paper"] + (f", page {p['page']}" if p["page"] else "")
            added += items.add(conn, source="chronam", kind="archive", category="news",
                               title=title, link=p["link"], summary=p["snippet"],
                               source_name=p["paper"], year=y, month=m, day=dd, precision="day",
                               uniq_key="chronam:" + p["link"])
        return added
