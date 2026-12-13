"""Topics: finer than categories (politics, fashion, food...), worked out
for each item from what the publisher says about it, with no outside service.

In order, an item's topic comes from:
1. the feed entry's own tags ("Politics", "Style"),
2. the section in the article's link (/politics/, /style/),
3. the feed's topic, when the feed is a section feed ("BBC News - Technology"),
4. words in the headline and summary, when they point clearly one way,
otherwise '' (general). Satire keeps its [satire] label whatever its topic.
"""
import re
from urllib.parse import urlparse

# (key, label, section/tag words, headline words). Section words are
# matched as whole tags, link path segments or words in a feed title;
# headline words need two hits, or one hit and nothing else.
TOPICS = [
    ("politics", "politics",
     "politics political elections election government congress parliament policy",
     "senate senator congress congressional parliament parliamentary election elections"
     " electoral ballot voters campaign governor lawmakers legislature legislation minister"
     " president presidential republican republicans democrat democrats democratic gop"
     " labour tory tories conservatives coalition impeachment referendum cabinet white-house"
     " supreme-court mp mps"),
    ("world", "world",
     "world international global foreign worldnews world-news africa asia europe middle-east"
     " middleeast americas latin-america",
     "un united-nations nato embassy diplomat diplomats diplomatic ceasefire sanctions"
     " summit refugees border treaty"),
    ("business", "business & money",
     "business economy economics markets market finance money companies industry"
     " personal-finance investing dealbook",
     "stocks stock shares investors earnings revenue profit profits ipo merger acquisition"
     " inflation economy economic gdp recession tariffs tariff fed interest-rates layoffs"
     " startup startups ceo bankruptcy dow nasdaq bitcoin crypto"),
    ("tech", "tech",
     "technology tech gadgets internet ai software computing cybersecurity mobile",
     "ai artificial-intelligence app apps software smartphone iphone android google apple"
     " microsoft meta openai chip chips semiconductor cyberattack hackers hack data-breach"
     " robot robots algorithm chatbot"),
    ("science", "science",
     "science space astronomy physics biology research",
     "scientists study researchers nasa telescope astronomers asteroid planet galaxy fossil"
     " species physics quantum genome dna spacecraft rocket mars moon"),
    ("health", "health",
     "health medicine medical wellness fitness well",
     "health hospital hospitals doctors patients disease virus vaccine vaccines cancer covid"
     " drug drugs fda cdc who medical mental-health diabetes obesity outbreak"),
    ("environment", "environment & climate",
     "environment climate energy green sustainability earth weather",
     "climate emissions carbon warming wildfire wildfires drought flooding hurricane"
     " renewable solar wind-power pollution deforestation biodiversity"),
    ("sports", "sports",
     "sport sports football soccer nfl nba mlb nhl cricket rugby tennis golf f1 olympics",
     "match game season coach playoff playoffs championship league cup tournament goal"
     " striker quarterback touchdown innings wicket grand-slam medal transfer"),
    ("entertainment", "entertainment",
     "entertainment movies film films tv television celebrity celebrities showbiz arts"
     " hollywood culture-entertainment",
     "movie film box-office actor actress netflix streaming series trailer oscar oscars emmy"
     " emmys celebrity hollywood premiere"),
    ("music", "music",
     "music",
     "album song songs singer rapper band tour concert grammy grammys billboard"),
    ("culture", "books & culture",
     "books culture arts art theater theatre design architecture",
     "novel novelist author book books museum exhibition painting poet poetry theater"
     " theatre"),
    ("fashion", "fashion & beauty",
     "fashion style beauty",
     "fashion runway designer couture beauty makeup skincare model vogue fashion-week"),
    ("food", "food",
     "food dining cooking recipes recipe drink drinks wine",
     "recipe recipes restaurant restaurants chef cooking food wine cocktail"),
    ("travel", "travel",
     "travel",
     "travel tourism tourists airline airlines airport flights hotel hotels destination"),
    ("gaming", "gaming",
     "gaming games videogames video-games esports",
     "game gaming nintendo playstation xbox steam esports gamers"),
]

KEYS = [t[0] for t in TOPICS]
LABELS = {t[0]: t[1] for t in TOPICS}
GENERAL = ""

_SECTION = {}
for _key, _label, _sec, _words in TOPICS:
    for w in _sec.split():
        _SECTION.setdefault(w, _key)
_WORDS = {}
for _key, _label, _sec, _words in TOPICS:
    for w in _words.split():
        _WORDS.setdefault(w.replace("-", " "), set()).add(_key)
_MULTI = sorted([w for w in _WORDS if " " in w], key=len, reverse=True)
_TOKEN = re.compile(r"[a-z0-9]+")


def valid(key):
    return key in LABELS


def label(key):
    return LABELS.get(key, "general")


def from_tags(tags):
    """Topic from the publisher's own tags or section names, or ''."""
    for t in tags or []:
        t = (t or "").strip().lower().replace("&", " ").replace("_", "-")
        if not t or len(t) > 40:
            continue
        hit = _SECTION.get(t) or _SECTION.get(t.replace(" ", "-"))
        if hit:
            return hit
        words = t.replace("-", " ").split()
        if 1 <= len(words) <= 3:
            for w in words:
                if w in _SECTION:
                    return _SECTION[w]
    return GENERAL


def from_link(link):
    """Topic from a section in the article's link (/politics/2026/...)."""
    try:
        path = urlparse(link or "").path.lower()
    except ValueError:
        return GENERAL
    parts = [p for p in path.split("/") if p]
    last = parts.pop() if parts else ""                    # the last part is the article
    parts = [p for p in parts if not p.isdigit()][:4]
    if re.fullmatch(r"[a-z]+(-[a-z]+)*-\d{5,}", last):     # BBC style: world-europe-12345678
        parts.append(last)
    for p in parts:
        if p in _SECTION:
            return _SECTION[p]
        head = p.split("-")[0]
        if head in _SECTION and len(head) > 3:             # world-europe-..., tech-news
            return _SECTION[head]
    return GENERAL


def from_text(text):
    """Topic from headline words, only when they point clearly one way."""
    s = " " + " ".join(_TOKEN.findall((text or "").lower().replace("'s ", " "))) + " "
    score = {}
    for phrase in _MULTI:
        if f" {phrase} " in s:
            for k in _WORDS[phrase]:
                score[k] = score.get(k, 0) + 2
            s = s.replace(f" {phrase} ", " ")
    for w in s.split():
        for k in _WORDS.get(w, ()):
            score[k] = score.get(k, 0) + 1
    if not score:
        return GENERAL
    best = sorted(score.items(), key=lambda kv: -kv[1])
    top, n = best[0]
    runner = best[1][1] if len(best) > 1 else 0
    if n >= 2 and n > runner or n == 1 and runner == 0 and len(s.split()) <= 25:
        return top
    return GENERAL


def for_feed(title, url, description=""):
    """A section feed's topic from its title or address ('BBC News -
    Technology', .../rss/politics.xml), or '' for a general feed."""
    words = _TOKEN.findall((title or "").lower())
    for w in words:
        if w in _SECTION and w not in ("world", "global", "international"):
            return _SECTION[w]
    try:
        path = urlparse(url or "").path.lower()
    except ValueError:
        path = ""
    for p in re.split(r"[/._-]", path):
        if p in _SECTION and p not in ("world", "global", "international"):
            return _SECTION[p]
    if any(w in ("world", "international", "worldnews") for w in words):
        return "world"
    return GENERAL


def for_item(title, summary="", link="", tags=None, feed_topic=""):
    return (from_tags(tags) or from_link(link) or feed_topic
            or from_text(f"{title} {summary or ''}"))


# ---------------------------------------------------------------- the database

def fill_feeds(conn):
    """Give a topic to feeds without one ('' counts as worked out)."""
    rows = conn.execute("SELECT id, title, url, description FROM feeds WHERE topic IS NULL").fetchall()
    for r in rows:
        conn.execute("UPDATE feeds SET topic = ? WHERE id = ?",
                     (for_feed(r["title"], r["url"], r["description"]), r["id"]))
    conn.commit()
    return len(rows)


def fill_missing(conn, limit=2000):
    """Give a topic to items stored before topics were recorded, a batch at
    a time. Returns how many were done (0 when finished)."""
    fill_feeds(conn)
    rows = conn.execute(
        "SELECT i.id, i.title, i.summary, i.link, i.kind, f.topic AS feed_topic FROM items i"
        " LEFT JOIN feeds f ON f.id = i.feed_id WHERE i.topic IS NULL LIMIT ?", (limit,)).fetchall()
    by_topic = {}
    for r in rows:
        if r["kind"] == "headline":
            t = for_item(r["title"], r["summary"], r["link"], None, r["feed_topic"] or "")
        else:          # encyclopedia events and old newspaper pages: words only
            t = from_text(f"{r['title']} {r['summary'] or ''}")
        by_topic.setdefault(t, []).append(r["id"])
    for t, ids in by_topic.items():
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            conn.execute(f"UPDATE items SET topic = ? WHERE id IN ({','.join('?' * len(chunk))})",  # values are ? parameters  # nosec B608
                         (t, *chunk))
    conn.commit()
    return len(rows)


def available(conn):
    """[(key, count)] for topics with items, in menu order."""
    rows = {r["topic"]: r["n"] for r in conn.execute(
        "SELECT topic, COUNT(*) AS n FROM items WHERE topic IS NOT NULL AND topic <> ''"
        " GROUP BY topic").fetchall()}
    return [(k, rows[k]) for k in KEYS if rows.get(k)]
