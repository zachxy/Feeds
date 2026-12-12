"""Archive source parsers and importers, against small recorded-format samples."""
import io
import json
import re
import zipfile

from fakes import FakeClient, Resp

from feedsapp import db, hdate
from feedsapp.history import chronam, curated, gdelt, wayback, wikidata, wikipedia


def items_of(conn, source):
    return conn.execute("SELECT * FROM items WHERE source = ? ORDER BY sort_key", (source,)).fetchall()


# ---------------------------------------------------------------- wayback

CDX_PAGE1 = json.dumps([["timestamp", "original", "statuscode", "digest"],
                        ["20080101000000", "http://ex.com/rss.xml", "200", "A"],
                        ["20080103000000", "http://ex.com/rss.xml", "200", "B"],
                        ["20080201000000", "http://ex.com/rss.xml", "200", "C"],
                        [], ["RESUMEKEY1"]])
CDX_PAGE2 = json.dumps([["timestamp", "original", "statuscode", "digest"],
                        ["20090101000000", "http://ex.com/rss.xml", "200", "D"]])
OLD_RSS = b"""<rss version="2.0"><channel><title>Ex</title>
<item><title>Story from 2008</title><link>http://ex.com/2008/a</link><pubDate>Mon, 31 Dec 2007 09:00:00 GMT</pubDate></item>
<item><title>Undated old story</title><link>http://ex.com/2008/b</link></item>
</channel></rss>"""


def test_parse_cdx_and_thin():
    rows, key = wayback.parse_cdx(CDX_PAGE1)
    assert [r["digest"] for r in rows] == ["A", "B", "C"] and key == "RESUMEKEY1"
    rows2, key2 = wayback.parse_cdx(CDX_PAGE2)
    assert len(rows2) == 1 and key2 is None
    assert [r["digest"] for r in wayback.thin(rows, 7)] == ["A", "C"]
    assert "resumeKey=RESUMEKEY1" in wayback.cdx_url("http://ex.com/rss.xml", "RESUMEKEY1")
    assert wayback.snapshot_url("20080101000000", "http://ex.com/rss.xml") == \
        "https://web.archive.org/web/20080101000000id_/http://ex.com/rss.xml"


def test_wayback_import_is_resumable(conn):
    fid, _ = db.upsert_feed(conn, "http://ex.com/rss.xml", "Ex Times", category="news")
    client = FakeClient([("resumeKey=", Resp(200, CDX_PAGE2)), ("/cdx/", Resp(200, CDX_PAGE1)),
                         ("id_/", Resp(200, OLD_RSS))])
    src = wayback.WaybackSource(wayback.WaybackSource({}).prepare(conn), client)
    assert src.plan(conn) == [str(fid)]
    assert src.run_unit(conn, str(fid)) == 2
    rows = items_of(conn, "wayback")
    dated = [r for r in rows if r["title"] == "Story from 2008"][0]
    assert (dated["year"], dated["month"], dated["day"], dated["precision"]) == (2007, 12, 31, "second")
    undated = [r for r in rows if r["title"] == "Undated old story"][0]
    assert undated["precision"] == "day" and undated["uncertain"] == 1
    assert "archive snapshot 2008-01-01" in undated["date_text"]
    assert undated["category"] == "news" and undated["feed_id"] == fid
    snapshot_calls = len([c for c in client.calls if "id_/" in c])
    assert snapshot_calls == 3                      # 4 snapshots thinned to 3
    src.run_unit(conn, str(fid))                    # rerun: snapshots already seen
    assert len([c for c in client.calls if "id_/" in c]) == snapshot_calls


# ---------------------------------------------------------------- gdelt

def make_zip(rows, name="x.csv"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, "\n".join("\t".join(r) for r in rows))
    return buf.getvalue()


def gkg_row(rid, date_s, coll, src, url, title):
    r = [""] * 27
    r[0], r[1], r[2], r[3], r[4] = rid, date_s, coll, src, url
    r[26] = f"<PAGE_LINKS></PAGE_LINKS><PAGE_TITLE>{title}</PAGE_TITLE>" if title else ""
    return r


def event_row(eid, d, a1, a2, root, code, articles, geo="", url=None):
    r = [""] * (58 if url else 57)
    r[0], r[1], r[6], r[16], r[25], r[26], r[28] = str(eid), d, a1, a2, "1", code, root
    r[31], r[32], r[33], r[50] = "5", "3", str(articles), geo
    if url:
        r[57] = url
    return r


def test_master_list_and_event_files():
    text = ("1 a http://data.gdeltproject.org/gdeltv2/20240101000000.export.CSV.zip\n"
            "2 b http://data.gdeltproject.org/gdeltv2/20240101000000.gkg.csv.zip\n"
            "3 c http://data.gdeltproject.org/gdeltv2/20240101001500.gkg.csv.zip\n"
            "4 d http://data.gdeltproject.org/gdeltv2/20240102000000.gkg.csv.zip\n")
    assert len(gdelt.parse_master_list(text, "20240101", "20240101")) == 2
    assert len(gdelt.parse_master_list(text, "20240101", "20240102", every=2)) == 2
    from datetime import date
    files = gdelt.event_files(date(2005, 6, 1), date(2013, 4, 2))
    assert files[0] == "2005.zip" and "200601.zip" in files and "201303.zip" in files
    assert files[-2:] == ["20130401.export.CSV.zip", "20130402.export.CSV.zip"]


def test_gdelt_articles(conn):
    rows = [gkg_row("1", "20240101093000", "1", "bbc.co.uk", "https://bbc.co.uk/a", "Headline &amp; one"),
            gkg_row("2", "20240101093000", "2", "x", "https://x/b", "Not web"),
            gkg_row("3", "20240101093000", "1", "x.com", "https://x.com/c", "")]
    client = FakeClient([("gkg", Resp(200, make_zip(rows)))])
    src = gdelt.GdeltArticlesSource({"per_file": 10}, client)
    assert src.run_unit(conn, "http://data.gdeltproject.org/gdeltv2/20240101093000.gkg.csv.zip") == 1
    r = items_of(conn, "gdelt")[0]
    assert r["title"] == "Headline & one" and r["source_name"] == "bbc.co.uk"
    assert (r["year"], r["month"], r["day"], r["seconds"]) == (2024, 1, 1, 9 * 3600 + 1800)
    assert r["kind"] == "headline"


def test_gdelt_events(conn):
    rows = [event_row(10, "19850704", "UNITED STATES", "CHINA", "04", "040", 50, "Beijing, China"),
            event_row(11, "19850705", "FRANCE", "", "14", "141", 5),
            event_row(12, "19850706", "", "GERMANY", "01", "010", 99)]
    top = gdelt.top_events(rows, min_articles=10, per_file=5)
    assert [r[0] for r in top] == ["10"]
    assert gdelt.event_title(rows[0]) == "United States consulted toward China (Beijing, China)"
    client = FakeClient([("1985.zip", Resp(200, make_zip(rows)))])
    src = gdelt.GdeltEventsSource({"min_articles": 10, "per_file": 3}, client)
    assert src.run_unit(conn, "1985.zip") == 1
    r = items_of(conn, "gdelt")[0]
    assert r["kind"] == "event" and r["link"] == "" and hdate.format_row(r) == "Jul 4, 1985"


# ---------------------------------------------------------------- wikipedia

PORTAL_DAY = """{{Current events|year=2005|month=03|day=4|content=
<!-- comment -->
'''Armed conflicts and attacks'''
*[[Iraq War]]
**Italian officials protest after an agent is shot at a checkpoint near [[Baghdad]]. ([https://news.example/x Reuters])
'''Science and technology'''
*[[NASA]] announces the [[Deep Impact (spacecraft)|Deep Impact]] probe is on course for comet [[Tempel 1]].<ref>x</ref>
'''Sports'''
*Short.
}}"""


def test_portal_day():
    out = wikipedia.portal_items(PORTAL_DAY, 2005, 3, 4, "Portal:Current events/2005 March 4")
    assert len(out) == 2
    a, b = out
    assert a["title"].startswith("Italian officials protest") and "Reuters" in a["title"]
    assert a["link"] == "https://en.wikipedia.org/wiki/Baghdad" and a["category"] == "news"
    assert a["summary"] == "Iraq War"
    assert b["link"] == "https://en.wikipedia.org/wiki/NASA" and b["category"] == "science"
    assert "Deep Impact probe" in b["title"] and "<ref>" not in b["title"]


def test_portal_month_page_split():
    trans = "{{Portal:Current events/2005 March 1}}\n{{Portal:Current events/2005 March 2}}"
    assert wikipedia.split_month_page(trans, 2005, 3)[0] == ["Portal:Current events/2005 March 1",
                                                             "Portal:Current events/2005 March 2"]
    inline = "==March 1, 1995==\n*Event one happened somewhere today.\n==March 2==\n*Event two happened too."
    titles, days = wikipedia.split_month_page(inline, 1995, 3)
    assert not titles and set(days) == {1, 2}


YEAR_1865 = """'''1865''' was a common year.
== Events ==
=== January–March ===
* [[January 31]] – The [[United States House of Representatives]] passes the [[Thirteenth Amendment to the United States Constitution|Thirteenth Amendment]].
* [[March 4]]
** [[Abraham Lincoln]] is sworn in for a second term as President.
** The Confederate Congress holds its final session in Richmond.
=== April ===
* The [[Treaty of Example]] is signed sometime this month (month only).
=== Date unknown ===
* The [[Matterhorn]] is first climbed this summer, sources say.
== Births ==
* [[January 1]] – Someone Famous, a person who should not appear.
"""


def test_year_page():
    out = wikipedia.parse_year_page(YEAR_1865, 1865)
    titles = [o["title"] for o in out]
    assert len(out) == 5 and not any("Famous" in t for t in titles)
    def by(prefix):
        return next(o for o in out if o["title"].startswith(prefix))
    a = by("The United States Hou")
    assert (a["month"], a["day"], a["precision"]) == (1, 31, "day")
    assert a["link"].endswith("/United_States_House_of_Representatives")
    lincoln = by("Abraham Lincoln is s")
    assert (lincoln["month"], lincoln["day"]) == (3, 4)
    assert lincoln["link"].endswith("/Abraham_Lincoln")
    treaty = by("The Treaty of Examp")
    assert (treaty["month"], treaty["precision"]) == (4, "month")
    assert by("The Matterhorn is fi")["precision"] == "year"


def test_bc_year_page():
    text = "== Events ==\n=== By place ===\n==== Roman Republic ====\n" \
           "* [[March 15]] – [[Julius Caesar]] is assassinated in the Senate.\n"
    out = wikipedia.parse_year_page(text, -43)
    assert wikipedia.year_page_title(-43) == "44 BC"
    o = out[0]
    assert (o["year"], o["month"], o["day"]) == (-43, 3, 15)
    assert hdate.format_date(o["year"], o["month"], o["day"], None, o["precision"]) == "Mar 15, 44 BCE"
    assert "Julian" in o["date_text"]


def test_wikipedia_sources_store(conn):
    client = FakeClient([("2005_March_4", Resp(200, PORTAL_DAY)),
                         ("March_2005", Resp(200, "{{Portal:Current events/2005 March 4}}")),
                         ("title=1865&", Resp(200, YEAR_1865))])
    src = wikipedia.PortalSource({}, client)
    assert src.run_unit(conn, "2005-03") == 2
    assert src.run_unit(conn, "2005-03") == 0          # idempotent
    ys = wikipedia.YearPagesSource({"topics": [""]}, client)
    assert ys.run_unit(conn, "1865|") == 5
    assert all(r["kind"] == "event" for r in items_of(conn, "wikipedia"))


# ---------------------------------------------------------------- chronicling america

LOC_JSON = {"results": [
    {"date": "1865-03-04", "partof_title": ["Evening star (Washington, D.C.) 1854-1972"],
     "url": "https://www.loc.gov/resource/sn83045462/1865-03-04/ed-1/?sp=1",
     "description": ["THE INAUGURATION. The ceremonies at the Capitol today ..."]},
    {"date": "bad"}, "junk"]}
LEGACY_JSON = {"totalItems": 1, "items": [
    {"date": "18650304", "title": "The New York herald.", "id": "/lccn/sn83030313/1865-03-04/ed-1/seq-1/",
     "sequence": 1, "ocr_eng": "NEW YORK HERALD   Saturday, March 4"}]}


def test_chronam_parsers(conn):
    a = chronam.parse_results(LOC_JSON)
    assert len(a) == 1 and a[0]["page"] == 1 and a[0]["date"] == (1865, 3, 4)
    assert a[0]["paper"].startswith("Evening star")
    b = chronam.parse_results(LEGACY_JSON)
    assert b[0]["link"] == "https://chroniclingamerica.loc.gov/lccn/sn83030313/1865-03-04/ed-1/seq-1/"
    assert "dates=1865-03-04" in chronam.query_url("loc", __import__("datetime").date(1865, 3, 4), 5)
    client = FakeClient([("loc.gov", Resp(200, json.dumps(LOC_JSON)))])
    src = chronam.ChronAmSource({"api": "loc", "per_day": 5}, client)
    assert src.run_unit(conn, "1865-03-04") == 1
    r = items_of(conn, "chronam")[0]
    assert r["kind"] == "archive" and r["title"].endswith(", page 1") and "INAUGURATION" in r["summary"]


# ---------------------------------------------------------------- wikidata

def binding(qid, label, time, prec, cal="Q1985727", desc="", circa=False):
    b = {"item": {"value": f"http://www.wikidata.org/entity/{qid}"}, "label": {"value": label},
         "time": {"value": time}, "prec": {"value": str(prec)},
         "cal": {"value": f"http://www.wikidata.org/entity/{cal}"},
         "article": {"value": f"https://en.wikipedia.org/wiki/{label.replace(' ', '_')}"}}
    if desc:
        b["desc"] = {"value": desc}
    if circa:
        b["circ"] = {"value": "http://www.wikidata.org/entity/Q5727902"}
    return b


def test_wikidata_parse():
    data = {"results": {"bindings": [
        binding("Q323", "Big Bang", "-13787000000-01-01T00:00:00Z", 0, desc="cosmological model"),
        binding("Q1", "Assassination of Julius Caesar", "-0043-03-13T00:00:00Z", 11, cal="Q1985786"),
        binding("Q1", "duplicate row", "-0043-03-13T00:00:00Z", 11),
        binding("Q2", "Some battle", "1066-01-01T00:00:00Z", 9, circa=True),
        binding("Q3", "Moon landing", "1969-07-20T20:17:40Z", 14, desc="spaceflight mission"),
        binding("Q4", "Bad", "not a date", 9)]}}
    out = {o["uniq_key"]: o for o in wikidata.parse_bindings(data)}
    assert len(out) == 4
    bb = out["wikidata:Q323"]
    assert bb["precision"] == "billion years" and bb["category"] == "science"
    assert hdate.format_date(bb["year"], precision=bb["precision"], now_year=2026) == "c. 13.8 billion years ago"
    caesar = out["wikidata:Q1"]
    assert (caesar["year"], caesar["month"], caesar["day"]) == (-43, 3, 15)
    assert "Julian" in caesar["date_text"] and caesar["category"] == "news"
    battle = out["wikidata:Q2"]
    assert battle["month"] is None and battle["uncertain"] and battle["precision"] == "year"
    moon = out["wikidata:Q3"]
    assert moon["precision"] == "second" and moon["seconds"] == 20 * 3600 + 17 * 60 + 40


def test_wikidata_plan_and_queries():
    w = wikidata.plan_windows(-10000, 2030)
    assert w[0][0] == -10000 and w[-1][1] == 2030
    assert all(a < b for a, b in w) and all(w[i][1] == w[i + 1][0] for i in range(len(w) - 1))
    q = wikidata.window_query(-500, 0)
    assert '"-0500-01-01T00:00:00Z"^^xsd:dateTime' in q and "?prec >= 6" in q
    assert "?prec <= 5" in wikidata.deep_query()
    assert ">=" not in wikidata.window_query(None, -10000).split("?prec >= 6")[1].split("&&")[0]


def test_wikidata_splits_full_windows(conn, monkeypatch):
    monkeypatch.setattr(wikidata, "LIMIT", 2)
    calls = []

    def fake_query(self, sparql, tries=3):
        calls.append(sparql)
        if '"1900-01-01' in sparql and '"1910-01-01' in sparql:   # whole window: too many
            return {"results": {"bindings": [binding("Q9", "x", "1901-01-01T00:00:00Z", 9)] * 2}}
        return {"results": {"bindings": [binding(f"Q{len(calls)}", f"Event {len(calls)} in a half window",
                                                 "1902-01-01T00:00:00Z", 9)]}}
    monkeypatch.setattr(wikidata.WikidataSource, "query", fake_query)
    src = wikidata.WikidataSource({}, client=object())
    assert src.run_unit(conn, "1900:1910") == 2 and len(calls) == 3


def test_curated(conn):
    rows = curated.load(now_year=2026)
    assert any(r["uniq_key"] == "curated:Big_Bang" for r in rows)
    assert curated.CuratedSource({}).run_unit(conn, "all") == len(rows)
    first = items_of(conn, "curated")[0]
    assert first["title"].startswith("The Big Bang")


DECADE_30S = """{{short description|Fourth decade of the first century AD}}
== Events ==
=== 30 AD ===
==== Roman Empire ====
* Lucius Aelius Lamia becomes governor of the province of Syria.
=== 31 AD ===
==== Roman Empire ====
* [[October 18]] – [[Sejanus]] is denounced before the Roman Senate and executed.
== Births ==
* Someone is born in a year that should be ignored.
"""


def test_year_candidates_for_early_years():
    assert wikipedia.year_page_candidates(30)[0] == "AD 30"
    assert wikipedia.year_page_candidates(476)[0] == "AD 476"
    assert wikipedia.year_page_candidates(1865) == ["1865"]
    assert wikipedia.year_page_candidates(-43) == ["44 BC"]
    assert wikipedia.year_page_candidates(30, "science") == ["30 in science"]


def test_decade_page_section_for_one_year():
    part = wikipedia.year_section(DECADE_30S, 31)
    out = wikipedia.parse_year_page(part, 31)
    assert [(o["month"], o["day"]) for o in out] == [(10, 18)]
    assert "Sejanus" in out[0]["title"]
    assert len(wikipedia.parse_year_page(wikipedia.year_section(DECADE_30S, 30), 30)) == 1
    assert wikipedia.year_section(DECADE_30S, 35) is None


def test_disambiguation_pages_are_skipped():
    assert wikipedia.is_disambiguation("'''79''' may refer to:\n* [[79 (number)]]")
    assert wikipedia.is_disambiguation("175 may also refer to:\n* [[175 (number)]]")
    assert not wikipedia.is_disambiguation(DECADE_30S)


class _FakeWiki(wikipedia.YearPagesSource):
    pages = {"AD 31": "#REDIRECT [[30s]]", "30s": DECADE_30S}

    def fetch_raw(self, title, redirects=2):
        t = self.pages.get(title)
        if t and t.startswith("#REDIRECT") and redirects:
            return self.fetch_raw(t[12:-2], redirects - 1)
        return t


def test_year_unit_follows_decade_redirect(conn):
    src = _FakeWiki({"start_year": 31, "end_year": 31, "topics": [""]})
    assert src.run_unit(conn, "31|") == 1
    row = conn.execute("SELECT * FROM items WHERE source='wikipedia'").fetchone()
    assert row["year"] == 31 and row["month"] == 10 and row["day"] == 18


def test_year_page_entities_and_other_years():
    text = ("== Events ==\n* [[August 19]] &#x2013; [[Augustus]], the first Roman emperor, dies at Nola.\n"
            "* AD 7 &ndash; The epoch of the Ethiopian calendar begins somewhere.\n")
    out = wikipedia.parse_year_page(text, 14)
    assert [(o["month"], o["day"]) for o in out] == [(8, 19)]
    assert out[0]["title"].startswith("Augustus")


def test_wikidata_slow_window_is_split(monkeypatch):
    src = wikidata.WikidataSource({"start": 0, "end": 4})
    seen = []

    def query(sparql, tries=3):
        lo = re.search(r'\?time >= "(\d+)', sparql).group(1)
        hi = re.search(r'\?time < "(\d+)', sparql).group(1)
        seen.append((int(lo), int(hi)))
        if int(hi) - int(lo) > 1:
            raise IOError("Response ended prematurely")
        return {"results": {"bindings": []}}
    monkeypatch.setattr(src, "query", query)
    assert src.fetch_window(0, 4) == []
    assert (0, 1) in seen and (3, 4) in seen


def test_wikidata_units_param():
    src = wikidata.WikidataSource({"units": ["deep", "0:100"]})
    src.prepare(None)
    assert src.plan(None) == ["deep", "0:100"]
