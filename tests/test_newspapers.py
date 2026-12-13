"""Open newspaper archive importers, against sample responses in each
service's documented format (none could be reached when they were written)."""
import json

import pytest

from feedsapp.history import jobs, newspapers as np
from tests.fakes import FakeClient, Resp


def rows(conn, source):
    return conn.execute("SELECT * FROM items WHERE source = ? ORDER BY id", (source,)).fetchall()


TROVE = {"category": [{"code": "newspaper", "records": {"total": 2, "article": [
    {"id": "1", "heading": "FEDERATION DAY.", "title": {"id": "35", "title": "The Sydney Morning Herald (NSW : 1842 - 1954)"},
     "date": "1901-01-01", "page": 7, "snippet": "The Commonwealth was proclaimed in Centennial Park",
     "troveUrl": "https://trove.nla.gov.au/newspaper/article/1"},
    {"id": "2", "heading": "", "title": {"title": "The Argus"}, "date": "1901-01-01",
     "troveUrl": "https://trove.nla.gov.au/newspaper/article/2"}]}}]}


def test_trove(conn, monkeypatch):
    monkeypatch.setenv("TROVE_API_KEY", "k")
    seen = []

    class C(FakeClient):
        def get(self, url, headers=None):
            seen.append(headers)
            return super().get(url, headers)
    c = C([("api.trove.nla.gov.au", Resp(200, json.dumps(TROVE)))])
    src = np.TroveSource(np.TroveSource({}).prepare(conn), c)
    assert src.plan(conn)[0] == "1803-01-01"
    assert src.run_unit(conn, "1901-01-01") == 1                    # the empty heading is skipped
    r = rows(conn, "trove")[0]
    assert r["title"] == "FEDERATION DAY. (The Sydney Morning Herald)"
    assert r["kind"] == "archive" and (r["year"], r["month"], r["day"]) == (1901, 1, 1) and r["precision"] == "day"
    assert r["link"] == "https://trove.nla.gov.au/newspaper/article/1" and "Centennial" in r["summary"]
    from urllib.parse import unquote_plus
    assert "1901-01-01T00:00:00Z" in unquote_plus(c.calls[0])
    assert seen[0] == {"X-API-KEY": "k"} and "k" not in c.calls[0].split("?")[1].split("&")   # key in a header, not the URL
    assert src.run_unit(conn, "1901-01-01") == 0                    # stored once


def test_missing_key_fails_the_job_with_a_reason(conn, monkeypatch):
    monkeypatch.delenv("TROVE_API_KEY", raising=False)
    jid = jobs.create(conn, "trove", {"start": "1901-01-01", "end": "1901-01-02"})
    assert jobs.run(conn, jid, client=FakeClient([])) == "failed"
    msg = conn.execute("SELECT last_message FROM backfill_jobs WHERE id = ?", (jid,)).fetchone()[0]
    assert "TROVE_API_KEY" in msg


DNZ = {"search": {"result_count": 1, "results": [
    {"title": "LOCAL AND GENERAL.", "date": ["1900-05-02T00:00:00.000Z"], "publisher": ["Otago Daily Times"],
     "landing_url": "https://paperspast.natlib.govt.nz/newspapers/ODT19000502.2.3",
     "description": "The weather yesterday was fine."}]}}


def test_digitalnz(conn, monkeypatch):
    monkeypatch.setenv("DIGITALNZ_API_KEY", "k")
    seen = {}

    class C(FakeClient):
        def get(self, url, headers=None):
            seen["headers"] = headers
            return super().get(url, headers)
    src = np.DigitalNZSource(np.DigitalNZSource({"start_year": 1900, "end_year": 1900, "pages_per_year": 2}).prepare(conn),
                             C([("api.digitalnz.org", Resp(200, json.dumps(DNZ)))]))
    assert src.plan(conn) == ["1900:1", "1900:2"]
    assert src.run_unit(conn, "1900:1") == 1
    assert seen["headers"] == {"Authentication-Token": "k"}
    r = rows(conn, "digitalnz")[0]
    assert r["title"] == "LOCAL AND GENERAL. (Otago Daily Times)" and r["day"] == 2 and r["lang"] == "en"


GALLICA = b"""<?xml version="1.0" encoding="UTF-8"?>
<srw:searchRetrieveResponse xmlns:srw="http://www.loc.gov/zing/srw/">
<srw:records><srw:record><srw:recordData>
<oai_dc:dc xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/" xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:title>Le Petit journal</dc:title><dc:date>1898-01-13</dc:date>
<dc:identifier>https://gallica.bnf.fr/ark:/12148/bpt6k6170961</dc:identifier>
<dc:type>fascicule</dc:type></oai_dc:dc>
</srw:recordData></srw:record></srw:records></srw:searchRetrieveResponse>"""


def test_gallica(conn):
    src = np.GallicaSource(np.GallicaSource({}).prepare(conn), FakeClient([("gallica.bnf.fr", Resp(200, GALLICA))]))
    assert src.run_unit(conn, "1898-01-13") == 1
    r = rows(conn, "gallica")[0]
    assert r["title"] == "Le Petit journal" and r["lang"] == "fr" and r["link"].endswith("bpt6k6170961")
    assert 'gallicapublication_date>="1898/01/13"' in np.gallica_url("1898-01-13", 5).replace("%3E%3D%22", '>="').replace("%2F", "/").replace("%22", '"')


EUROPEANA = {"items": [{"title": ["Wiener Zeitung - 1848-03-15"], "guid": "https://www.europeana.eu/item/9200300/x",
                        "year": ["1848"], "edmTimespanLabel": [{"def": "1848-03-15"}],
                        "dataProvider": ["Österreichische Nationalbibliothek"], "language": ["de"]}]}


def test_europeana(conn, monkeypatch):
    monkeypatch.setenv("EUROPEANA_API_KEY", "k")
    src = np.EuropeanaSource(np.EuropeanaSource({}).prepare(conn), FakeClient([("api.europeana.eu", Resp(200, json.dumps(EUROPEANA)))]))
    assert src.run_unit(conn, "1848:1") == 1
    r = rows(conn, "europeana")[0]
    assert r["lang"] == "de" and (r["year"], r["month"], r["day"]) == (1848, 3, 15)
    assert r["source_name"] == "Österreichische Nationalbibliothek"


ONI = {"items": [{"date": "19120415", "title": "The Morning Oregonian.", "id": "/lccn/sn83025138/1912-04-15/ed-1/seq-1/",
                  "sequence": 1, "ocr_eng": "TITANIC SINKS"}]}


def test_oni_resolves_links_to_the_state_site(conn):
    src = np.OniSource(np.OniSource({}).prepare(conn), FakeClient([("oregonnews.uoregon.edu", Resp(200, json.dumps(ONI)))]))
    assert src.run_unit(conn, "1912-04-15") == 1
    r = rows(conn, "oni")[0]
    assert r["link"] == "https://oregonnews.uoregon.edu/lccn/sn83025138/1912-04-15/ed-1/seq-1/"
    assert r["title"] == "The Morning Oregonian, page 1"
    with pytest.raises(ValueError):
        np.OniSource({"site": "atlantis"}).plan(conn)


VERIDIAN = b"""<?xml version="1.0"?><VeridianXMLResponse><SearchResponse><SearchResults>
<SearchResult><LogicalSectionID>LAH19060419.2.2</LogicalSectionID><LogicalSectionTitle>THE CITY IN RUINS</LogicalSectionTitle>
<DocumentDate>19060419</DocumentDate><PublicationTitle>Los Angeles Herald</PublicationTitle>
<LogicalSectionSnippet>Fire follows the earthquake</LogicalSectionSnippet></SearchResult>
</SearchResults></SearchResponse></VeridianXMLResponse>"""


def test_veridian(conn):
    src = np.VeridianSource(np.VeridianSource({}).prepare(conn), FakeClient([("cdnc.ucr.edu", Resp(200, VERIDIAN))]))
    assert src.run_unit(conn, "1906-04-19") == 1
    r = rows(conn, "veridian")[0]
    assert r["title"] == "THE CITY IN RUINS (Los Angeles Herald)" and r["link"] == "https://cdnc.ucr.edu/?a=d&d=LAH19060419.2.2"
    assert (r["year"], r["month"], r["day"]) == (1906, 4, 19)


IA = {"response": {"docs": [{"identifier": "dailyexpress-1938-10-01", "title": "Daily Express 1938-10-01",
                             "date": "1938-10-01T00:00:00Z", "language": "English"}]}}


def test_internet_archive(conn):
    src = np.InternetArchiveSource(np.InternetArchiveSource({"start": "1938-09", "end": "1938-11"}).prepare(conn),
                                   FakeClient([("archive.org/advancedsearch", Resp(200, json.dumps(IA)))]))
    assert src.plan(conn) == ["1938-09", "1938-10", "1938-11"]
    assert src.run_unit(conn, "1938-10") == 1
    r = rows(conn, "iarchive")[0]
    assert r["link"] == "https://archive.org/details/dailyexpress-1938-10-01" and r["lang"] == "en"
    assert "1938-10-31" in np.ia_url("newspapers", "1938-10", 5).replace("%3A", ":").replace("+", " ")
    assert "1938-12-31" in np.ia_url("newspapers", "1938-12", 5).replace("%3A", ":").replace("+", " ")
