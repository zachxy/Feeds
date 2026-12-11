"""Fetching against a local HTTP server: conditional GETs, robots.txt,
rate limit, dead-feed marking, discovery and OPML import."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import fixture

from feedsapp import db, discover, fetcher, opml
from feedsapp.polite import PoliteClient

ETAG = '"v1"'


class Handler(BaseHTTPRequestHandler):
    log = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        Handler.log.append((self.path, dict(self.headers), time.monotonic()))
        if self.path == "/robots.txt":
            return self._send(200, b"User-agent: *\nDisallow: /private/\n", "text/plain")
        if self.path in ("/rss.xml", "/private/rss.xml"):
            if self.headers.get("If-None-Match") == ETAG:
                return self._send(304, b"")
            return self._send(200, fixture("rss.xml"), "application/rss+xml", {"ETag": ETAG})
        if self.path == "/feed.json":
            return self._send(200, fixture("feed.json"), "application/feed+json")
        if self.path == "/":
            return self._send(200, fixture("page.html"), "text/html")
        return self._send(500, b"boom")

    def _send(self, code, body, ctype="text/plain", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server():
    Handler.log = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def client(interval=0):
    return PoliteClient(min_interval=interval, user_agent="FeedsBot/test (+http://test/about)")


def test_fetch_conditional_and_user_agent(conn, server):
    fid, _ = db.upsert_feed(conn, server + "/rss.xml", category="news")
    c = client()
    assert fetcher.fetch_all(conn, c) == 2
    f = conn.execute("SELECT * FROM feeds WHERE id=?", (fid,)).fetchone()
    assert f["etag"] == ETAG and f["status"] == "ok" and f["title"] == "Example News"
    assert f["site_url"] == "https://example.com/"
    assert fetcher.fetch_all(conn, c) == 0                       # fetched minutes ago: not due
    assert fetcher.fetch_all(conn, c, now=db.now() + fetcher.MIN_AGE + 1) == 0
    feed_reqs = [h for p, h, _ in Handler.log if p == "/rss.xml"]
    assert feed_reqs[1].get("If-None-Match") == ETAG
    assert all(h["User-Agent"].startswith("FeedsBot/") for _, h, _ in Handler.log)
    stored = conn.execute("SELECT summary FROM items").fetchall()
    assert all("FULL ARTICLE" not in r["summary"] for r in stored)


def test_robots_disallow(conn, server):
    db.upsert_feed(conn, server + "/private/rss.xml", category="news")
    fetcher.fetch_all(conn, client())
    f = conn.execute("SELECT * FROM feeds").fetchone()
    assert f["fail_count"] == 1 and "robots" in f["last_error"]
    assert not any(p == "/private/rss.xml" for p, _, _ in Handler.log)


def test_rate_limit_per_host(server):
    c = client(interval=0.4)
    for _ in range(3):
        c.get(server + "/rss.xml")
    times = [t for p, _, t in Handler.log]  # robots + 3 feed requests
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert len(times) == 4 and min(gaps) >= 0.38


def test_dead_after_five_failures_and_weekly_retry(conn, server):
    fid, _ = db.upsert_feed(conn, server + "/broken.xml", category="news")
    c = client()
    for i in range(5):
        fetcher.fetch_all(conn, c, now=db.now() + fetcher.MIN_AGE + 1)
    f = conn.execute("SELECT * FROM feeds WHERE id=?", (fid,)).fetchone()
    assert f["status"] == "dead" and f["fail_count"] == 5
    assert fetcher.due_feeds(conn) == []           # not retried right away
    later = db.now() + fetcher.DEAD_RETRY + 1
    assert [r["id"] for r in fetcher.due_feeds(conn, later)] == [fid]
    # a success brings it back
    conn.execute("UPDATE feeds SET url=? WHERE id=?", (server + "/rss.xml", fid))
    f = conn.execute("SELECT * FROM feeds WHERE id=?", (fid,)).fetchone()
    fetcher.fetch_one(conn, c, f)
    f = conn.execute("SELECT * FROM feeds WHERE id=?", (fid,)).fetchone()
    assert f["status"] == "ok" and f["fail_count"] == 0


def test_feed_links_in_html():
    links = discover.feed_links_in_html(fixture("page.html", "r"), "https://site.example/blog/")
    assert links == ["https://site.example/rss.xml", "https://cdn.example.com/atom.xml"]


def test_discover(server):
    url, meta = discover.discover(client(), server + "/")
    assert url == server + "/rss.xml" and meta["title"] == "Example News"
    url, meta = discover.discover(client(), server + "/feed.json")
    assert url.endswith("/feed.json")


OPML = """<?xml version="1.0"?><opml version="1.0"><body>
<outline text="Science"><outline text="Space Daily" xmlUrl="https://space.example/rss" /></outline>
<outline text="Funny"><outline text="The Onion" xmlUrl="https://www.theonion.com/rss" /></outline>
<outline text="Loose Feed" xmlUrl="https://loose.example/rss" description="Opinion columns daily" />
</body></opml>"""


def test_opml_import(conn):
    assert opml.import_opml(conn, OPML, "test") == 3
    rows = {r["title"]: r for r in conn.execute("SELECT * FROM feeds")}
    assert rows["Space Daily"]["category"] == "science" and not rows["Space Daily"]["needs_review"]
    # known satire domain wins over the list's "Funny" folder
    assert rows["The Onion"]["category"] == "satire"
    # no category in the list: guessed and flagged
    assert rows["Loose Feed"]["needs_review"] == 1
    assert rows["Loose Feed"]["category"] == "opinion"
    assert opml.import_opml(conn, OPML, "test") == 0


def test_opml_lenient():
    broken = '<opml><body><outline text="X"><outline text="A "quoted" name" title="A "quoted" name" xmlUrl="https://q.example/rss" type="rss" /></outline></body></opml>'
    out = opml.parse_opml(broken)
    assert out[0]["url"] == "https://q.example/rss" and out[0]["label"] == "X"
