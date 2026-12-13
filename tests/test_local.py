import re
import time

from feedsapp import areas, db, items, localnews
from feedsapp.web import create_app


def _csrf(c, url):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(url).get_data(as_text=True)).group(1)


def _setup(conn):
    now = int(time.time())
    out = {}
    for key, title, head in [("southlake", "Southlake paper", "Southlake council approves new park plan"),
                             ("dallas", "Dallas paper", "Dallas transit board votes on fares"),
                             ("dfw", "Metro TV", "Storm warning for the whole metroplex tonight")]:
        fid, _ = db.upsert_feed(conn, f"https://{key}.example/feed", title=title, category="local")
        conn.execute("UPDATE feeds SET areas = ? WHERE id = ?", (areas.pack([key]), fid))
        items.add_headline_at(conn, ts=now - 60, source="feed", category="local", title=head,
                              link=f"https://{key}.example/1", feed_id=fid, source_name=title)
        out[key] = fid
    conn.commit()
    return out


def test_areas_expand():
    assert areas.expand(["southlake"]) == ["southlake"]
    assert "southlake" in areas.expand(["dfw"]) and "dallas" in areas.expand(["dfw"])
    assert areas.expand(["nowhere"]) == []
    assert areas.unpack(areas.pack(["dallas", "bogus", "keller"])) == ["dallas", "keller"]


def test_local_page_follows_chosen_areas(db_path, conn):
    _setup(conn)
    c = create_app(db_path).test_client()
    page = c.get("/c/local").get_data(as_text=True)
    assert "Which areas do you want" in page
    assert c.post("/areas", data={"area": ["dallas"]}).status_code == 400        # CSRF token needed
    r = c.post("/areas", data={"csrf": _csrf(c, "/c/local"), "area": ["southlake"], "next": "//evil.example"})
    assert r.headers["Location"] in ("/c/local", "http://localhost/c/local")
    page = c.get("/c/local").get_data(as_text=True)
    assert "Southlake council" in page and "Dallas transit" not in page and "metroplex" not in page
    page = c.get("/c/local?area=dfw").get_data(as_text=True)          # a region includes its places
    assert "Southlake council" in page and "Dallas transit" in page and "metroplex" in page
    assert "Dallas transit" in c.get("/c/local?all=1").get_data(as_text=True)
    assert "Southlake council" in c.get("/my").get_data(as_text=True)
    assert "local news areas" in c.get("/settings").get_data(as_text=True)


def test_import_tags_areas_and_skips_missing(conn, tmp_path):
    lst = tmp_path / "l.txt"
    lst.write_text("southlake,grapevine | Paper | https://paper.example | https://paper.example/rss\n"
                   "keller | Nothing | https://none.example\n"
                   "nowhere | Bad area | https://x.example\n")
    entries = localnews.read_list(str(lst))
    assert len(entries) == 2

    class Resp:
        def __init__(self, url, body, status=200):
            self.url, self.content, self.status_code, self.text = url, body, status, body.decode()

    rss = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>Paper</title><link>https://paper.example</link>'
           b'<item><title>Park opens</title><link>https://paper.example/1</link></item></channel></rss>')

    class Client:
        def get(self, url, headers=None):
            if url == "https://paper.example/rss":
                return Resp(url, rss)
            return Resp(url, b"<html></html>", 404)

    added, skipped, left = localnews.run(conn, client=Client(), entries=entries)
    assert (added, skipped, left) == (1, 1, 0)
    f = conn.execute("SELECT category, areas FROM feeds WHERE url = 'https://paper.example/rss'").fetchone()
    assert f["category"] == "local" and f["areas"] == ",southlake,grapevine,"
    assert localnews.run(conn, client=Client(), entries=entries) == (0, 0, 0)    # each tried once
