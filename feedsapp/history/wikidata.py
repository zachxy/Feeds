"""Wikidata: dated items (point in time P585 or start time P580) that have an
English Wikipedia article, from the Big Bang to the present.

Queries run against https://query.wikidata.org/sparql one at a time, split
into time windows. Deep-time items (precision coarser than 10,000 years) are
fetched in one query by precision instead of by date, since very large
negative years are awkward to compare as xsd:dateTime.

Assumptions to check against Wikidata's RDF documentation before a large
back-fill: timeValue years are astronomical (XSD 1.1: year 0 = 1 BCE) and
normalized to the proleptic Gregorian calendar, with the original calendar
model in wikibase:timeCalendarModel. Dates whose model is Julian are
converted back to Julian for display (set "julian_display": false to skip).
"""
import re
import time
from urllib.parse import urlencode

from .. import hdate, items
from .jobs import Source, check_response

ENDPOINT = "https://query.wikidata.org/sparql"
JULIAN = "http://www.wikidata.org/entity/Q1985786"
CIRCA = "http://www.wikidata.org/entity/Q5727902"
LIMIT = 10000

PRECISION = {0: "billion years", 1: "million years", 2: "million years", 3: "million years",
             4: "millennium", 5: "millennium", 6: "millennium", 7: "century", 8: "decade",
             9: "year", 10: "month", 11: "day", 12: "second", 13: "second", 14: "second"}

QUERY = """SELECT ?item ?label ?desc ?article ?time ?prec ?cal ?circ WHERE {{
  {{ ?item p:P585 ?st . ?st psv:P585 ?tv . }} UNION {{ ?item p:P580 ?st . ?st psv:P580 ?tv . }}
  ?tv wikibase:timeValue ?time ; wikibase:timePrecision ?prec ; wikibase:timeCalendarModel ?cal .
  {filter}
  ?article schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> .
  ?item rdfs:label ?label . FILTER(LANG(?label) = "en")
  OPTIONAL {{ ?item schema:description ?desc . FILTER(LANG(?desc) = "en") }}
  OPTIONAL {{ ?st pq:P1480 ?circ . }}
  FILTER NOT EXISTS {{ ?item wdt:P31 wd:Q5 }}
  FILTER NOT EXISTS {{ ?item wdt:P1080 ?universe }}
  FILTER NOT EXISTS {{ ?item wdt:P1441 ?work }}
  FILTER NOT EXISTS {{ ?item wdt:P225 ?taxonName }}
  FILTER NOT EXISTS {{ ?item wdt:P31 ?fc . VALUES ?fc {{ {fictional} }} }}
}} LIMIT {limit}"""

# Species and other taxa (P225, taxon name) are dated by first appearance:
# not events. Fictional things usually carry "from narrative universe" (P1080) or
# "present in work" (P1441); Q14897293 (fictional entity) catches the rest.
FICTIONAL = "wd:Q14897293"


def _xsd_year(y):
    return f"-{abs(y):04d}" if y < 0 else f"{y:04d}"


def window_query(lo, hi, limit=LIMIT):
    """Items with precision >= millennium dated in [lo, hi) (astronomical
    years); lo=None means no lower bound."""
    lower = "" if lo is None else f'&& ?time >= "{_xsd_year(lo)}-01-01T00:00:00Z"^^xsd:dateTime '
    f = (f'FILTER(?prec >= 6 {lower}'
         f'&& ?time < "{_xsd_year(hi)}-01-01T00:00:00Z"^^xsd:dateTime)')
    return QUERY.format(filter=f, limit=limit, fictional=FICTIONAL)


def deep_query(limit=LIMIT):
    return QUERY.format(filter="FILTER(?prec <= 5)", limit=limit, fictional=FICTIONAL)


def plan_windows(start=-10000, end=2100):
    """Ever narrower windows toward the present, where items are dense."""
    edges, y = [], start
    for until, step in ((-3000, 7000), (0, 500), (1000, 100), (1500, 50), (1800, 10),
                        (1900, 5), (end, 1)):
        while y < min(until, end):
            nxt = min(y + step, until, end)
            edges.append((y, nxt))
            y = nxt
    return edges


_TIME = re.compile(r"^([+-]?\d+)-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})")


def parse_time(value, precision_code):
    """-> (year, month, day, seconds) trimmed to the precision, or None."""
    m = _TIME.match(value or "")
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    secs = int(m.group(4)) * 3600 + int(m.group(5)) * 60 + int(m.group(6))
    p = PRECISION.get(precision_code, "year")
    if p not in ("month", "day", "second"):
        return y, None, None, None
    if p == "month":
        return y, mo or None, None, None
    if p == "day":
        return y, mo or None, d or None, None
    return y, mo or None, d or None, secs


EVENT_WORDS = [
    (r"\b(battle|war|siege|treaty|election|revolution|coronation|assassination|uprising|"
     r"rebellion|coup|massacre|referendum|independence|invasion|conquest|empire|dynasty)\b", "news"),
    (r"\b(olympic|championship|cup|tournament|season|grand prix|marathon|games)\b", "sports"),
    (r"\b(eclipse|comet|supernova|extinction|eruption|earthquake|impact|discovery|launch|"
     r"mission|spacecraft|expedition|telescope|epoch|era|period|glaciation)\b", "science"),
    (r"\b(company|bank|stock|market|crash|merger|recession)\b", "business"),
    (r"\b(software|computer|internet|algorithm)\b", "tech"),
]


def guess_category(label, desc, year):
    if year < -100000:
        return "science"
    text = f"{label} {desc}".lower()
    for pattern, cat in EVENT_WORDS:
        if re.search(pattern, text):
            return cat
    return "other"


def parse_bindings(data, julian_display=True):
    """SPARQL JSON -> list of item dicts (one per Wikidata item)."""
    seen, out = set(), []
    for b in data.get("results", {}).get("bindings", []):
        qid = b.get("item", {}).get("value", "").rsplit("/", 1)[-1]
        if not qid or qid in seen:
            continue
        try:
            prec = int(b["prec"]["value"])
        except (KeyError, ValueError):
            continue
        t = parse_time(b.get("time", {}).get("value"), prec)
        if not t:
            continue
        seen.add(qid)
        y, mo, d, s = t
        note = f"Wikidata {b['time']['value']} (precision {prec})"
        if julian_display and b.get("cal", {}).get("value") == JULIAN and mo and d:
            y, mo, d = hdate.gregorian_to_julian(y, mo, d)
            note += "; shown in the Julian calendar"
        label = b.get("label", {}).get("value", "")
        desc = b.get("desc", {}).get("value", "")
        out.append({
            "title": label, "summary": desc, "link": b.get("article", {}).get("value", ""),
            "year": y, "month": mo, "day": d, "seconds": s,
            "precision": PRECISION.get(prec, "year"),
            "uncertain": b.get("circ", {}).get("value") == CIRCA,
            "category": guess_category(label, desc, y), "date_text": note,
            "uniq_key": f"wikidata:{qid}",
        })
    return out


class WikidataSource(Source):
    name = "wikidata"
    description = "dated Wikidata items with a Wikipedia article, Big Bang to today"
    interval = 5.0

    def prepare(self, conn):
        self.params.setdefault("start", -10000)
        self.params.setdefault("end", hdate.current_year() + 5)
        self.params.setdefault("julian_display", True)
        return self.params

    def plan(self, conn):
        if self.params.get("units"):          # re-run chosen units, e.g. ones that failed
            return list(self.params["units"])
        start = int(self.params["start"])
        return ["deep", f"before:{start}"] + [f"{a}:{b}" for a, b in plan_windows(
            start, int(self.params["end"]))]

    def query(self, sparql, tries=3):
        """Run a SPARQL query. The query service cuts off answers that take
        too long; those are retried after a pause, then the error is raised
        so a window can be split."""
        url = ENDPOINT + "?" + urlencode({"query": sparql, "format": "json"})
        for attempt in range(tries):
            try:
                r = check_response(self.client.get(url, headers={"Accept": "application/sparql-results+json"}))
                r.raise_for_status()
                return r.json()
            except (IOError, ValueError) as e:      # cut-off body, timeout, bad JSON, 5xx
                if attempt == tries - 1 or "429" in str(e):
                    raise
                time.sleep(10 * (attempt + 1))

    def fetch_window(self, lo, hi, depth=0):
        try:
            data = self.query(window_query(lo, hi), tries=2 if hi - lo > 1 else 3)
        except (IOError, ValueError):
            if hi - lo > 1 and depth < 12:          # too slow as a whole: split it
                mid = (lo + hi) // 2
                return self.fetch_window(lo, mid, depth + 1) + self.fetch_window(mid, hi, depth + 1)
            raise
        rows = data.get("results", {}).get("bindings", [])
        if len(rows) >= LIMIT and hi - lo > 1 and depth < 12:
            mid = (lo + hi) // 2
            return self.fetch_window(lo, mid, depth + 1) + self.fetch_window(mid, hi, depth + 1)
        return parse_bindings(data, self.params.get("julian_display", True))

    def run_unit(self, conn, unit):
        jd = self.params.get("julian_display", True)
        if unit == "deep":
            found = parse_bindings(self.query(deep_query()), jd)
        elif unit.startswith("before:"):
            found = parse_bindings(self.query(window_query(None, int(unit.split(":")[1]))), jd)
        else:
            lo, hi = map(int, unit.split(":"))
            found = self.fetch_window(lo, hi)
        added = 0
        for it in found:
            added += items.add(conn, source="wikidata", kind="event", source_name="Wikidata", **it)
        return added
