"""Open newspaper archives run by national, state and non-profit libraries.

Each item is one old newspaper article or issue, stored as kind "archive"
with the headline or issue title, a short snippet (at most 300 characters,
like every summary here) and a link to the library's own page. Full text is
never copied in.

    trove       Trove, National Library of Australia (articles). Free key:
                TROVE_API_KEY. https://trove.nla.gov.au/about/create-something/using-api
    digitalnz   Papers Past, National Library of New Zealand, through the
                DigitalNZ API (articles). Free key: DIGITALNZ_API_KEY.
    gallica     Gallica, Bibliothèque nationale de France (issues). No key.
    europeana   Europeana newspapers from European libraries (issues). Free
                key: EUROPEANA_API_KEY.
    oni         US state newspaper sites built on Open ONI, the software
                behind Chronicling America, which share its JSON search API
                (front pages). No key. Pass the site with base=https://...
    veridian    US state newspaper sites built on Veridian (articles), e.g.
                the California Digital Newspaper Collection. No key. Pass
                the site with base=https://...
    iarchive    Newspapers on the Internet Archive (issues). No key.

None of these could be reached when this was written, so request and field
names follow each service's documentation and are read defensively. Run a
short range first (start=... end=...) and look at what arrives before a long
back-fill. Each library's terms ask for credit, which the source label on
every item ("via trove" and so on) and the link to the original give; check
current terms before commercial use.
"""
import os
import re
import defusedxml.ElementTree as SafeET
from datetime import date, timedelta
from urllib.parse import urlencode, urljoin

from .. import items
from ..parse import clean_text, truncate
from .chronam import parse_results as chronam_results
from .jobs import Source, check_response

# Known sites for the multi-site sources, so a job can name one by key.
ONI_SITES = {
    "oregon": "https://oregonnews.uoregon.edu",
    "nebraska": "https://nebnewspapers.unl.edu",
}
VERIDIAN_SITES = {
    "california": "https://cdnc.ucr.edu",
    "colorado": "https://www.coloradohistoricnewspapers.org",
    "illinois": "https://idnc.library.illinois.edu",
}


class MissingKey(Exception):
    pass


def _key(name):
    k = os.environ.get(name, "").strip()
    if not k:
        raise MissingKey(f"set {name} (a free key from the library's site) and resume the job")
    return k


def _first(v):
    if isinstance(v, list):
        return _first(v[0]) if v else ""
    if isinstance(v, dict):
        return v.get("def") or v.get("en") or next(iter(v.values()), "") if v else ""
    return v if v is not None else ""


def _ymd(v):
    m = re.search(r"(\d{4})[-/.]?(\d{2})?[-/.]?(\d{2})?", str(_first(v)))
    if not m:
        return None
    y, mo, d = int(m.group(1)), m.group(2), m.group(3)
    return y, int(mo) if mo and 1 <= int(mo) <= 12 else None, int(d) if d and mo and 1 <= int(d) <= 31 else None


def store(conn, source, *, title, link, date_parts, paper="", snippet="", lang="", uniq=None):
    """Add one archive item; returns 1 if new."""
    title = clean_text(str(title or ""))
    if not title or not date_parts or not link or not str(link).startswith("http"):
        return 0
    y, m, d = date_parts
    precision = "day" if d else "month" if m else "year"
    if paper and paper.lower() not in title.lower():
        title = f"{title} ({paper})"
    return int(items.add(conn, source=source, kind="archive", category="news", title=title,
                         link=link, summary=truncate(clean_text(str(snippet or ""))),
                         source_name=paper or items.SOURCES[source], year=y, month=m, day=d,
                         precision=precision, uniq_key=f"{source}:{link}", lang=lang))


def _days(start, end):
    d, e = date.fromisoformat(start), date.fromisoformat(end)
    out = []
    while d <= e:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _pages(years, pages):
    return [f"{y}:{p}" for y in years for p in range(1, pages + 1)]


# ---------------------------------------------------------------- Trove

TROVE = "https://api.trove.nla.gov.au/v3/result"


def trove_url(day, n):
    q = f"date:[{day}T00:00:00Z TO {day}T00:00:00Z]"
    return TROVE + "?" + urlencode({"category": "newspaper", "q": q, "n": n, "reclevel": "brief",
                                    "encoding": "json", "sortby": "relevance"})


def trove_articles(data):
    out = []
    for cat in data.get("category") or []:
        recs = (cat.get("records") or {}).get("article") or []
        for a in recs:
            paper = _first((a.get("title") or {}).get("title") if isinstance(a.get("title"), dict) else a.get("title"))
            paper = re.sub(r"\s*\(.*?\)\s*$", "", str(paper or "")).strip()
            link = a.get("troveUrl") or a.get("url") or ""
            if link and not link.startswith("http"):
                link = "https://trove.nla.gov.au" + link
            out.append({"title": a.get("heading"), "link": link, "date": _ymd(a.get("date")),
                        "paper": paper, "snippet": a.get("snippet") or ""})
    return out


class TroveSource(Source):
    name = "trove"
    description = "Trove (National Library of Australia): newspaper articles, one unit per day"
    interval = 1.5

    def prepare(self, conn):
        self.params.setdefault("start", "1803-01-01")
        self.params.setdefault("end", "1955-12-31")
        self.params.setdefault("per_day", 20)
        return self.params

    def plan(self, conn):
        _key("TROVE_API_KEY")          # fail at once, with the reason, if there is no key
        return _days(self.params["start"], self.params["end"])

    def run_unit(self, conn, unit):
        # Keys go in a header, never the URL, so they can't end up in job logs.
        r = check_response(self.client.get(trove_url(unit, int(self.params["per_day"])),
                                           headers={"X-API-KEY": _key("TROVE_API_KEY")}))
        r.raise_for_status()
        return sum(store(conn, "trove", title=a["title"], link=a["link"], date_parts=a["date"],
                         paper=a["paper"], snippet=a["snippet"], lang="en") for a in trove_articles(r.json()))


# ---------------------------------------------------------------- DigitalNZ / Papers Past

DIGITALNZ = "https://api.digitalnz.org/v3/records.json"


def digitalnz_url(year, page, per_page):
    return DIGITALNZ + "?" + urlencode([("and[display_collection][]", "Papers Past"),
                                        ("and[year][]", str(year)), ("per_page", per_page),
                                        ("page", page), ("sort", "date"), ("direction", "asc")])


def digitalnz_records(data):
    out = []
    for r in (data.get("search") or {}).get("results") or []:
        out.append({"title": r.get("title"), "link": r.get("landing_url") or r.get("source_url") or "",
                    "date": _ymd(r.get("date")), "paper": _first(r.get("publisher")) or "",
                    "snippet": r.get("description") or ""})
    return out


class DigitalNZSource(Source):
    name = "digitalnz"
    description = "Papers Past (National Library of New Zealand): articles, units of year and page"
    interval = 1.5

    def prepare(self, conn):
        self.params.setdefault("start_year", 1839)
        self.params.setdefault("end_year", 1989)
        self.params.setdefault("pages_per_year", 10)
        self.params.setdefault("per_page", 100)
        return self.params

    def plan(self, conn):
        _key("DIGITALNZ_API_KEY")          # fail at once, with the reason, if there is no key
        p = self.params
        return _pages(range(int(p["start_year"]), int(p["end_year"]) + 1), int(p["pages_per_year"]))

    def run_unit(self, conn, unit):
        year, page = unit.split(":")
        key = _key("DIGITALNZ_API_KEY")
        r = check_response(self.client.get(digitalnz_url(year, page, int(self.params["per_page"])),
                                           headers={"Authentication-Token": key}))
        r.raise_for_status()
        return sum(store(conn, "digitalnz", title=a["title"], link=a["link"], date_parts=a["date"],
                         paper=a["paper"], snippet=a["snippet"], lang="en")
                   for a in digitalnz_records(r.json()))


# ---------------------------------------------------------------- Gallica

GALLICA = "https://gallica.bnf.fr/SRU"
NS = {"srw": "http://www.loc.gov/zing/srw/", "dc": "http://purl.org/dc/elements/1.1/",
      "oai_dc": "http://www.openarchives.org/OAI/2.0/oai_dc/"}


def gallica_url(day, n):
    d = day.replace("-", "/")
    q = (f'dc.type all "fascicule" and gallicapublication_date>="{d}"'
         f' and gallicapublication_date<="{d}"')
    return GALLICA + "?" + urlencode({"operation": "searchRetrieve", "version": "1.2", "query": q,
                                      "maximumRecords": n, "startRecord": 1})


def gallica_records(xml_bytes):
    root = SafeET.fromstring(xml_bytes)
    out = []
    for rec in root.iter("{http://www.loc.gov/zing/srw/}record"):
        dc = {}
        for el in rec.iter():
            if el.tag.startswith("{http://purl.org/dc/elements/1.1/}") and (el.text or "").strip():
                dc.setdefault(el.tag.split("}")[1], []).append(el.text.strip())
        link = next((i for i in dc.get("identifier", []) if i.startswith("http")), "")
        title = (dc.get("title") or [""])[0]
        out.append({"title": title, "link": link, "date": _ymd((dc.get("date") or [""])[0]),
                    "paper": title.split(" : ")[0].strip(), "snippet": " ".join(dc.get("description", [])[:1])})
    return out


class GallicaSource(Source):
    name = "gallica"
    description = "Gallica (Bibliothèque nationale de France): newspaper issues, one unit per day"
    interval = 2.0

    def prepare(self, conn):
        self.params.setdefault("start", "1789-01-01")
        self.params.setdefault("end", "1950-12-31")
        self.params.setdefault("per_day", 20)
        return self.params

    def plan(self, conn):
        return _days(self.params["start"], self.params["end"])

    def run_unit(self, conn, unit):
        r = check_response(self.client.get(gallica_url(unit, min(50, int(self.params["per_day"])))))
        r.raise_for_status()
        return sum(store(conn, "gallica", title=a["title"], link=a["link"], date_parts=a["date"],
                         snippet=a["snippet"], lang="fr") for a in gallica_records(r.content))


# ---------------------------------------------------------------- Europeana

EUROPEANA = "https://api.europeana.eu/record/v2/search.json"


def europeana_url(year, start, rows):
    return EUROPEANA + "?" + urlencode([("query", "*"), ("theme", "newspaper"),
                                        ("qf", f"YEAR:{year}"), ("rows", rows), ("start", start),
                                        ("profile", "standard")])


def europeana_records(data):
    out = []
    for r in data.get("items") or []:
        link = _first(r.get("guid")) or _first(r.get("edmIsShownAt"))
        lang = str(_first(r.get("language")) or "")[:2].lower()
        out.append({"title": _first(r.get("title")) or _first(r.get("dcTitleLangAware")),
                    "link": link, "date": _ymd(_first(r.get("edmTimespanLabel")) or _first(r.get("year"))),
                    "paper": _first(r.get("dataProvider")), "snippet": _first(r.get("dcDescription")),
                    "lang": lang})
    return out


class EuropeanaSource(Source):
    name = "europeana"
    description = "Europeana: newspaper issues from European libraries, units of year and page"
    interval = 1.5

    def prepare(self, conn):
        self.params.setdefault("start_year", 1700)
        self.params.setdefault("end_year", 1950)
        self.params.setdefault("pages_per_year", 5)
        self.params.setdefault("per_page", 100)
        return self.params

    def plan(self, conn):
        _key("EUROPEANA_API_KEY")          # fail at once, with the reason, if there is no key
        p = self.params
        return _pages(range(int(p["start_year"]), int(p["end_year"]) + 1), int(p["pages_per_year"]))

    def run_unit(self, conn, unit):
        year, page = unit.split(":")
        rows = int(self.params["per_page"])
        r = check_response(self.client.get(europeana_url(year, (int(page) - 1) * rows + 1, rows),
                                           headers={"X-Api-Key": _key("EUROPEANA_API_KEY")}))
        r.raise_for_status()
        return sum(store(conn, "europeana", title=a["title"], link=a["link"], date_parts=a["date"],
                         paper=a["paper"], snippet=a["snippet"], lang=a["lang"])
                   for a in europeana_records(r.json()))


# ---------------------------------------------------------------- Open ONI state sites

def oni_url(base, day, n):
    s = date.fromisoformat(day).strftime("%m/%d/%Y")
    return base.rstrip("/") + "/search/pages/results/?" + urlencode(
        {"dateFilterType": "range", "date1": s, "date2": s, "sequence": 1, "rows": n, "format": "json"})


def _site(params, sites):
    base = params.get("base") or sites.get(params.get("site", ""), "")
    if not base.startswith("http"):
        raise ValueError(f"give site= (one of {', '.join(sites)}) or base=https://...")
    return base.rstrip("/")


class OniSource(Source):
    name = "oni"
    description = "US state newspaper sites on Open ONI (Chronicling America's software): front pages, one unit per day"
    interval = 3.0

    def prepare(self, conn):
        self.params.setdefault("site", "oregon")
        self.params.setdefault("start", "1846-01-01")
        self.params.setdefault("end", "1963-12-31")
        self.params.setdefault("per_day", 20)
        return self.params

    def plan(self, conn):
        _site(self.params, ONI_SITES)
        return _days(self.params["start"], self.params["end"])

    def run_unit(self, conn, unit):
        base = _site(self.params, ONI_SITES)
        r = check_response(self.client.get(oni_url(base, unit, int(self.params["per_day"]))))
        if r.status_code == 404:
            return 0
        r.raise_for_status()
        added = 0
        for p in chronam_results(r.json()):
            link = p["link"]
            if link.startswith("https://chroniclingamerica.loc.gov/"):   # relative ids resolve to the site
                link = base + link[len("https://chroniclingamerica.loc.gov"):]
            title = p["paper"] + (f", page {p['page']}" if p["page"] else "")
            added += store(conn, "oni", title=title, link=link, date_parts=p["date"],
                           paper=p["paper"], snippet=p["snippet"], lang="en")
        return added


# ---------------------------------------------------------------- Veridian state sites

def veridian_url(base, day, n):
    y, m, d = day.split("-")
    # Veridian search restricted to one day, article level, XML output.
    return base.rstrip("/") + "/?" + urlencode({"a": "q", "r": 1, "results": 1, "e": f"-------en-{n}--1--txt-txIN--------1",
                                                "dafyq": y, "dafmq": m, "dafdq": d, "datyq": y, "datmq": m,
                                                "datdq": d, "txq": "", "f": "XML"})


def veridian_records(xml_bytes, base):
    root = SafeET.fromstring(xml_bytes)
    out = []
    for el in root.iter():
        if el.tag.split("}")[-1] not in ("LogicalSection", "Article", "SearchResult"):
            continue
        get = {c.tag.split("}")[-1]: (c.text or "").strip() for c in el.iter() if c is not el}
        title = get.get("LogicalSectionTitle") or get.get("ArticleTitle") or get.get("Title")
        oid = get.get("LogicalSectionID") or get.get("ArticleID") or get.get("DocumentID") or ""
        day = get.get("DocumentDate") or get.get("Date") or ""
        paper = get.get("PublicationTitle") or get.get("DocumentTitle") or ""
        if not (title and oid):
            continue
        out.append({"title": title, "link": urljoin(base + "/", f"?a=d&d={oid}"), "date": _ymd(day),
                    "paper": paper, "snippet": get.get("LogicalSectionSnippet") or get.get("Snippet") or ""})
    return out


class VeridianSource(Source):
    name = "veridian"
    description = "US state newspaper sites on Veridian (e.g. California, Colorado, Illinois): articles, one unit per day"
    interval = 3.0

    def prepare(self, conn):
        self.params.setdefault("site", "california")
        self.params.setdefault("start", "1846-01-01")
        self.params.setdefault("end", "1950-12-31")
        self.params.setdefault("per_day", 20)
        return self.params

    def plan(self, conn):
        _site(self.params, VERIDIAN_SITES)
        return _days(self.params["start"], self.params["end"])

    def run_unit(self, conn, unit):
        base = _site(self.params, VERIDIAN_SITES)
        r = check_response(self.client.get(veridian_url(base, unit, int(self.params["per_day"]))))
        r.raise_for_status()
        return sum(store(conn, "veridian", title=a["title"], link=a["link"], date_parts=a["date"],
                         paper=a["paper"], snippet=a["snippet"], lang="en")
                   for a in veridian_records(r.content, base))


# ---------------------------------------------------------------- Internet Archive

IA_SEARCH = "https://archive.org/advancedsearch.php"


def ia_url(collection, month, rows):
    y, m = month.split("-")
    last = (date(int(y) + (m == "12"), int(m) % 12 + 1, 1) - timedelta(days=1)).isoformat()
    q = f"collection:({collection}) AND mediatype:(texts) AND date:[{month}-01 TO {last}]"
    return IA_SEARCH + "?" + urlencode([("q", q), ("fl[]", "identifier"), ("fl[]", "title"),
                                        ("fl[]", "date"), ("fl[]", "description"), ("fl[]", "language"),
                                        ("rows", rows), ("page", 1), ("output", "json")])


def ia_records(data):
    out = []
    for r in (data.get("response") or {}).get("docs") or []:
        ident = r.get("identifier")
        if not ident:
            continue
        lang = str(_first(r.get("language")) or "").lower()
        out.append({"title": _first(r.get("title")), "link": f"https://archive.org/details/{ident}",
                    "date": _ymd(r.get("date")), "snippet": _first(r.get("description")),
                    "lang": {"english": "en", "eng": "en", "french": "fr", "fre": "fr",
                             "german": "de", "ger": "de", "spanish": "es", "spa": "es"}.get(lang, lang[:2])})
    return out


class InternetArchiveSource(Source):
    name = "iarchive"
    description = "Internet Archive newspaper collections: issues, one unit per month"
    interval = 2.0

    def prepare(self, conn):
        self.params.setdefault("collection", "newspapers")
        self.params.setdefault("start", "1700-01")
        self.params.setdefault("end", date.today().strftime("%Y-%m"))
        self.params.setdefault("per_month", 50)
        return self.params

    def plan(self, conn):
        y, m = map(int, self.params["start"].split("-"))
        ey, em = map(int, self.params["end"].split("-"))
        out = []
        while (y, m) <= (ey, em):
            out.append(f"{y:04d}-{m:02d}")
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return out

    def run_unit(self, conn, unit):
        r = check_response(self.client.get(ia_url(self.params["collection"], unit, int(self.params["per_month"]))))
        r.raise_for_status()
        return sum(store(conn, "iarchive", title=a["title"], link=a["link"], date_parts=a["date"],
                         snippet=a["snippet"], lang=a["lang"]) for a in ia_records(r.json()))


SOURCES = (TroveSource, DigitalNZSource, GallicaSource, EuropeanaSource, OniSource,
           VeridianSource, InternetArchiveSource)
