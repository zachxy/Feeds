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


def test_saint_beat_brings_wider_areas():
    got = areas.expand(["saint-beat"], wider=True)
    assert got[0] == "saint-beat" and {"comminges", "haute-garonne", "occitanie", "fr"} <= set(got)
    assert "toulouse" not in got and "dallas" not in got          # not every other place around it
    assert areas.expand(["saint-beat"]) == ["saint-beat"]
    assert "saint-beat" in areas.expand(["haute-garonne"])
    assert areas.category_for(["fr"]) == "news" and areas.category_for(["saint-beat"]) == "local"


def test_french_local_page_and_translation(db_path, conn, monkeypatch):
    from feedsapp import translate
    now = int(time.time())
    ids = {}
    for key, title, head, lang in [("saint-beat", "La Dépêche Saint-Béat", "Fermeture de la route du col de Menté", "fr"),
                                   ("fr", "Le Monde", "Le gouvernement annonce une réforme des retraites", "fr"),
                                   ("toulouse", "actu Toulouse", "Travaux sur la ligne B du métro", "fr")]:
        fid, _ = db.upsert_feed(conn, f"https://{key}.example/feed", title=title,
                                category=areas.category_for([key]))
        conn.execute("UPDATE feeds SET areas = ? WHERE id = ?", (areas.pack([key]), fid))
        ids[key] = items.add_headline_at(conn, ts=now - 60, source="feed", category=areas.category_for([key]),
                                         title=head, link=f"https://{key}.example/1", feed_id=fid,
                                         source_name=title, summary="Résumé.")
        conn.execute("UPDATE items SET lang = ? WHERE title = ?", (lang, head))
    conn.commit()
    calls = []

    def fake(texts, source):
        calls.append((list(texts), source))
        return [f"EN:{t}" for t in texts]
    monkeypatch.setattr(translate, "translate_texts", fake)
    c = create_app(db_path).test_client()
    tok = _csrf(c, "/c/local")
    c.post("/areas", data={"csrf": tok, "area": ["saint-beat"], "wider": "1"})
    page = c.get("/c/local").get_data(as_text=True)
    assert "col de Menté" in page and "retraites" in page and "ligne B" not in page
    # Scheduled: titles of followed-area foreign headlines.
    assert translate.fill_recent(conn, deadline=time.time() + 30) == 3
    page = c.get("/c/local").get_data(as_text=True)
    assert "col de Menté" in page                                   # translations are opt-in
    c.post("/prefs/translate", data={"csrf": tok, "on": "1"})
    page = c.get("/c/local").get_data(as_text=True)
    assert "EN:Fermeture de la route du col de Menté" in page and "[translated from fr]" in page
    # An article on request, then shown as a machine translation.
    iid = conn.execute("SELECT id FROM items WHERE title LIKE 'Travaux%'").fetchone()[0]
    assert c.post(f"/i/{iid}/translate", data={}).status_code == 400            # CSRF token needed
    r = c.post(f"/i/{iid}/translate", data={"csrf": tok})
    art = c.get(r.headers["Location"]).get_data(as_text=True)
    assert "machine translation from French" in art and "EN:Résumé." in art
    # The daily allowance is respected.
    monkeypatch.setenv("TRANSLATE_DAILY_CHARS", "10")
    other = conn.execute("SELECT id FROM items WHERE title LIKE 'Le gouvernement%'").fetchone()[0]
    conn.execute("DELETE FROM translations WHERE item_id = ?", (other,))
    conn.commit()
    r = c.post(f"/i/{other}/translate", data={"csrf": tok})
    assert "trmsg=limit" in r.headers["Location"]
    assert "allowance is used up" in c.get(r.headers["Location"]).get_data(as_text=True)


def test_mymemory_splits_long_text(monkeypatch):
    from feedsapp import translate
    sent = []

    class R:
        status_code = 200

        def __init__(self, q):
            self.q = q

        def json(self):
            return {"responseStatus": 200, "responseData": {"translatedText": "x" * 3}}

    class S:
        def get(self, url, params=None, timeout=None):
            sent.append(params["q"])
            return R(params["q"])
    monkeypatch.delenv("DEEPL_API_KEY", raising=False)
    monkeypatch.delenv("LIBRETRANSLATE_URL", raising=False)
    monkeypatch.setattr(translate, "_http", lambda: S())
    out = translate.translate_texts(["Phrase un. " * 120], "fr")
    assert len(out) == 1 and all(len(q.encode()) <= 480 for q in sent) and len(sent) > 1
