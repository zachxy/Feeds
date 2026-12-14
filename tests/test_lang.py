"""Item languages: detection, feed declarations, the filter."""
from feedsapp import db, items, lang
from feedsapp.fetcher import record_success, store_items
from feedsapp.parse import parse_feed
from feedsapp.web import create_app

CASES = [
    ("Council approves new budget after a long debate over the city's schools", "en"),
    ("El Gobierno aprueba la reforma de las pensiones tras un largo debate en el Congreso", "es"),
    ("Le gouvernement présente son budget pour l'année prochaine dans un climat tendu", "fr"),
    ("Die Regierung will die Steuern für kleine Unternehmen im nächsten Jahr senken", "de"),
    ("Il governo approva la manovra dopo un lungo confronto con le regioni", "it"),
    ("O governo anuncia novas medidas para a economia após a reunião com os bancos", "pt"),
    ("Het kabinet wil de belasting voor kleine bedrijven verlagen in het nieuwe jaar", "nl"),
    ("Rząd zapowiada zmiany w podatkach dla małych firm od przyszłego roku", "pl"),
    ("Hükümet küçük işletmeler için yeni vergi düzenlemesini açıkladı", "tr"),
    ("Правительство объявило о новых мерах поддержки экономики", "ru"),
    ("Уряд оголосив про нові заходи підтримки економіки", "uk"),
    ("الحكومة تعلن عن إجراءات جديدة لدعم الاقتصاد", "ar"),
    ("政府宣布新的经济支持措施", "zh"),
    ("政府が新たな経済対策を発表しました", "ja"),
    ("정부가 새로운 경제 지원 대책을 발표했다", "ko"),
    ("सरकार ने अर्थव्यवस्था के लिए नए उपायों की घोषणा की", "hi"),
    ("Η κυβέρνηση ανακοίνωσε νέα μέτρα για την οικονομία", "el"),
    ("Pemerintah mengumumkan langkah baru untuk mendukung ekonomi yang sedang melambat", "id"),
]


def test_detect_common_languages():
    wrong = [(t, want, lang.detect(t)) for t, want in CASES if lang.detect(t) != want]
    assert wrong == []


def test_unclear_headlines_are_not_guessed():
    assert lang.detect("Apple iPhone 17 Pro Max review") == ""
    assert lang.detect("Barcelona 2-1 Madrid") == ""
    assert lang.detect("") == ""


def test_normalize():
    assert lang.normalize("en-US") == "en" and lang.normalize("EN_gb") == "en"
    assert lang.normalize("iw") == "he" and lang.normalize("eng") == "en"
    assert lang.normalize("x-klingon") == "" and lang.normalize(None) == ""


def test_item_language_sources(conn):
    items.add(conn, source="wikidata", kind="event", category="news", title="Big Bang",
              year=-13787000000, precision="million years", uniq_key="wd:1")
    items.add(conn, source="gdelt", kind="headline", category="news",
              title="El Gobierno aprueba la reforma de las pensiones tras un largo debate",
              year=2020, precision="day", link="https://e.example/a")
    items.add(conn, source="feed", kind="headline", category="news", title="Barcelona 2-1 Madrid",
              year=2020, precision="day", link="https://e.example/b", feed_lang="es-ES")
    items.add(conn, source="feed", kind="headline", category="news", title="Barcelona 3-0 Getafe",
              year=2020, precision="day", link="https://e.example/c")
    got = [r[0] for r in conn.execute("SELECT lang FROM items ORDER BY id")]
    assert got == ["en", "es", "es", "und"]


RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Diario</title><link>https://d.example/</link>
<language>es-es</language><item><title>Barcelona 3-0 Getafe</title><link>https://d.example/1</link></item>
</channel></rss>"""
ATOM = b"""<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom" xml:lang="de">
<title>Zeitung</title><entry><title>Bayern 2-0 Dortmund</title><link href="https://z.example/1"/>
<id>1</id><updated>2026-01-01T00:00:00Z</updated></entry></feed>"""


def test_feed_declared_language():
    assert parse_feed(RSS)[0]["lang"] == "es-es"
    assert parse_feed(ATOM)[0]["lang"] == "de"


def test_first_fetch_fixes_unknown_items(conn):
    fid = db.upsert_feed(conn, "https://d.example/rss", "Diario")[0]
    meta, its = parse_feed(RSS)
    store_items(conn, fid, its)                   # feed language not known yet
    assert conn.execute("SELECT lang FROM items").fetchone()[0] == "und"
    record_success(conn, dict(conn.execute("SELECT * FROM feeds WHERE id=?", (fid,)).fetchone()), meta=meta)
    assert conn.execute("SELECT lang FROM items").fetchone()[0] == "es"
    assert conn.execute("SELECT lang FROM feeds").fetchone()[0] == "es"


def test_fill_missing_and_migration(conn):
    items.add(conn, source="feed", kind="headline", category="news",
              title="Le gouvernement présente son budget pour l'année prochaine", year=2020,
              precision="day", link="https://f.example/a")
    conn.execute("UPDATE items SET lang = ''")
    conn.commit()
    assert lang.fill_missing(conn) == 1 and lang.fill_missing(conn) == 0
    assert conn.execute("SELECT lang FROM items").fetchone()[0] == "fr"


def test_old_database_gets_columns(db_path):
    c = db.connect(db_path)
    db.init(c)
    c.execute("DROP INDEX items_lang")
    if c.dialect == "sqlite":
        c.execute("ALTER TABLE items DROP COLUMN lang")
        c.execute("ALTER TABLE feeds DROP COLUMN lang")
    else:
        c.execute("ALTER TABLE items DROP COLUMN lang")
        c.execute("ALTER TABLE feeds DROP COLUMN lang")
    c.commit()
    db.init(c)
    assert "lang" in db._columns(c, "items") and "lang" in db._columns(c, "feeds")
    c.close()


def test_language_filter_page(db_path, conn):
    items.add(conn, source="gdelt", kind="headline", category="news",
              title="El Gobierno aprueba la reforma de las pensiones tras un largo debate",
              year=2020, month=1, day=1, precision="day", link="https://e.example/a")
    items.add(conn, source="gdelt", kind="headline", category="news",
              title="Council approves new budget after a long debate over the schools",
              year=2020, month=1, day=1, precision="day", link="https://e.example/b")
    conn.commit()
    app = create_app(db_path)
    app.testing = True
    c = app.test_client()
    html = c.get("/?lang=es&from=2020&to=2020").get_data(as_text=True)
    assert "pensiones" in html and "Council approves" not in html
    assert '<option value="es" selected>Spanish (1)</option>' in html
    assert 'lang="es"' in html and "<span>es</span>" in html
    html = c.get("/?from=2020&to=2020").get_data(as_text=True)
    assert "pensiones" in html and "Council approves" in html
    assert c.get("/?lang=<script>").status_code == 200
