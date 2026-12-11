"""Plain-text reader view: an item's full text, shown inside Feeds.

Full text is shown only where we may show it:

  feed       text the publisher put in its own feed (content:encoded, Atom
             <content>, JSON Feed content_html, or a long <description>),
             shown the way any feed reader shows it, credited to the feed
  wayback    the same, from an archived copy of the feed
  chronam    Chronicling America OCR text: public domain
  wikipedia  the article's plain-text extract: CC BY-SA 4.0, credited

Everything else (GDELT, feeds that only give a teaser) shows the stored
summary and a link to the original. Article pages are never scraped.

Bodies are stored as a small list of blocks so the page can be rebuilt as
plain HTML with no markup from the source:
  {"t": "p"|"h"|"q"|"li"|"pre", "x": text}  and  {"t": "img", "src": url, "alt": text}
Images stay on the publisher's server; the page links to them (https only).
"""
import json
import logging
import re
import time
from html import unescape
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urljoin, urlsplit

from . import db, licensed

log = logging.getLogger(__name__)

MAX_CHARS = 100_000          # keeps an article page well under 200 KB
MAX_IMAGES = 30
MIN_FULL_TEXT = 500          # shorter feed content is a teaser, not an article
RETRY_AFTER = 7 * 86400      # how long a failed lazy fetch is remembered

BLOCK_TAGS = {"p": "p", "div": "p", "section": "p", "article": "p", "figcaption": "p",
              "h1": "h", "h2": "h", "h3": "h", "h4": "h", "h5": "h", "h6": "h",
              "blockquote": "q", "li": "li", "pre": "pre", "td": "p", "dd": "p", "dt": "p"}
SKIP_TAGS = {"script", "style", "noscript", "iframe", "object", "embed", "svg", "form",
             "button", "select", "textarea", "template", "head", "nav", "video", "audio"}
_WS = re.compile(r"[ \t\r\n\f\v ]+")

LICENSES = {
    "feed": "Text and images as published in {name}'s own feed. © the publisher.",
    "wayback": "Text and images as published in {name}'s own feed, from an archived copy "
               "(Internet Archive). © the publisher.",
    "chronam": "Public domain. OCR text from Chronicling America (Library of Congress); "
               "it may contain reading errors, so check the page scan.",
    "wikipedia": "From Wikipedia, under the Creative Commons Attribution-ShareAlike 4.0 licence. "
                 "Images have their own licences; see each image's file page.",
}


# ---------------------------------------------------------------- HTML -> blocks

class _Blocks(HTMLParser):
    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.out, self.buf, self.kind = base, [], [], "p"
        self.skip = 0
        self.pre = 0

    def flush(self):
        text = "".join(self.buf)
        text = text.strip("\n") if self.kind == "pre" else _WS.sub(" ", text).strip()
        if text:
            self.out.append({"t": self.kind, "x": text})
        self.buf, self.kind = [], "p"

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in BLOCK_TAGS:
            self.flush()
            self.kind = BLOCK_TAGS[tag]
            if tag == "pre":
                self.pre += 1
        elif tag == "br":
            self.buf.append("\n" if self.pre else " ")
        elif tag == "img":
            a = dict(attrs)
            img = image_block(a.get("src") or a.get("data-src") or "", a.get("alt") or "", self.base,
                              a.get("width"), a.get("height"))
            if img:
                self.flush()
                self.out.append(img)

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in BLOCK_TAGS:
            self.flush()
            if tag == "pre":
                self.pre = max(0, self.pre - 1)

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)


def image_block(src, alt, base, width=None, height=None):
    """An image block for an https image, or None (tracking pixels, data:,
    javascript:, plain http and relative URLs without a base are dropped)."""
    src = (src or "").strip()
    if not src:
        return None
    src = urljoin(base or "", src)
    if urlsplit(src).scheme != "https" or len(src) > 2000:
        return None
    for v in (width, height):
        if v and v.strip().isdigit() and int(v) <= 2:
            return None
    return {"t": "img", "src": src, "alt": _WS.sub(" ", unescape(alt or "")).strip()[:300]}


def html_to_blocks(html, base=""):
    p = _Blocks(base)
    try:
        p.feed(html or "")
        p.close()
    except Exception:          # malformed markup: keep what was read
        pass
    p.flush()
    return limit(p.out)


def text_to_blocks(text):
    """Plain text with blank lines between paragraphs."""
    paras = re.split(r"\n\s*\n", (text or "").replace("\r\n", "\n"))
    return limit([{"t": "p", "x": _WS.sub(" ", p).strip()} for p in paras if p.strip()])


def limit(blocks):
    out, chars, imgs = [], 0, 0
    for b in blocks:
        if b["t"] == "img":
            if imgs >= MAX_IMAGES or any(o.get("src") == b["src"] for o in out):
                continue
            imgs += 1
        else:
            room = MAX_CHARS - chars
            if room <= 0 or len(b["x"]) > room:
                if room > 200:
                    cut = b["x"][:room]
                    out.append({**b, "x": cut[:cut.rfind(" ")] if " " in cut else cut})
                out.append({"t": "p", "x": "[The rest is cut here; read the full text at the original.]"})
                break
            chars += len(b["x"])
        out.append(b)
    return out


def text_length(blocks):
    return sum(len(b.get("x", "")) for b in blocks if b["t"] != "img")


# ---------------------------------------------------------------- storage

def store(conn, item_id, blocks, license_key, origin=""):
    """Save a body (replacing an empty or failed one). Empty blocks record a miss."""
    now = db.now()
    conn.execute("DELETE FROM item_bodies WHERE item_id = ? AND (chars = 0)", (item_id,))
    conn.execute("INSERT OR IGNORE INTO item_bodies (item_id, blocks_json, chars, license, origin, fetched_at)"
                 " VALUES (?,?,?,?,?,?)",
                 (item_id, json.dumps(blocks, ensure_ascii=False), text_length(blocks), license_key,
                  origin[:1000], now))


def store_feed_content(conn, item_id, content, link, source):
    """Keep publisher feed content if it is a real article, not a teaser."""
    blocks = html_to_blocks(content, link)
    if text_length(blocks) < MIN_FULL_TEXT:
        return False
    store(conn, item_id, blocks, source, link)
    return True


def load(conn, item_id):
    r = conn.execute("SELECT * FROM item_bodies WHERE item_id = ?", (item_id,)).fetchone()
    if not r:
        return None
    return {"blocks": json.loads(r["blocks_json"]), "chars": r["chars"], "license": r["license"],
            "origin": r["origin"], "fetched_at": r["fetched_at"]}


# ---------------------------------------------------------------- lazy sources

WIKI = re.compile(r"^https?://en\.(?:m\.)?wikipedia\.org/wiki/([^?#]+)")
CHRONAM = re.compile(r"^(https?://chroniclingamerica\.loc\.gov/lccn/[^?#]+/seq-\d+)/?")
WIKI_API = "https://en.wikipedia.org/w/api.php"


def lazy_kind(item):
    """Which lazy fetcher applies to this item, if any."""
    link = item["link"] or ""
    if item["kind"] == "headline" and item["category"] != "satire" and licensed.match(link):
        return "licensed"
    if item["source"] == "chronam" and CHRONAM.match(link):
        return "chronam"
    if item["kind"] == "event" and WIKI.match(link):
        return "wikipedia"
    return None


def wikipedia_blocks(client, link):
    title = unquote(WIKI.match(link).group(1)).replace("_", " ")
    url = (f"{WIKI_API}?action=query&format=json&formatversion=2&redirects=1"
           f"&prop=extracts|pageimages&explaintext=1&exsectionformat=wiki"
           f"&piprop=original|name&titles={quote(title)}")
    r = client.get(url)
    if r.status_code != 200:
        raise IOError(f"HTTP {r.status_code}")
    pages = (r.json().get("query") or {}).get("pages") or []
    if not pages or pages[0].get("missing"):
        return [], link
    page = pages[0]
    blocks = []
    orig = (page.get("original") or {}).get("source")
    img = image_block(orig, page.get("title", ""), "")
    if img:
        img["credit"] = "https://en.wikipedia.org/wiki/File:" + quote((page.get("pageimage") or "").replace(" ", "_"))
        blocks.append(img)
    for para in (page.get("extract") or "").split("\n"):
        para = para.strip()
        if not para:
            continue
        m = re.fullmatch(r"(=+)\s*(.*?)\s*=+", para)
        if m:
            if m.group(2) in ("See also", "References", "Notes", "External links", "Further reading",
                              "Sources", "Citations", "Bibliography"):
                break
            blocks.append({"t": "h", "x": m.group(2)})
        else:
            blocks.append({"t": "p", "x": para})
    while blocks and blocks[-1]["t"] == "h":
        blocks.pop()
    canonical = "https://en.wikipedia.org/wiki/" + quote(page.get("title", title).replace(" ", "_"))
    return limit(blocks), canonical


def chronam_blocks(client, link):
    """OCR text of a newspaper page. Lines are joined into paragraphs; OCR
    rarely marks paragraphs, so long runs are split every ~12 lines."""
    url = CHRONAM.match(link).group(1) + "/ocr.txt"
    r = client.get(url)
    if r.status_code != 200:
        raise IOError(f"HTTP {r.status_code}")
    lines = [ln.strip() for ln in r.text.splitlines()]
    paras, cur = [], []
    for ln in lines + [""]:
        if not ln or len(cur) >= 12:
            if cur:
                paras.append(re.sub(r"(\w)- (\w)", r"\1\2", " ".join(cur)))
                cur = []
        if ln:
            cur.append(ln)
    return limit([{"t": "p", "x": p} for p in paras if len(p) > 1]), url


def licensed_blocks(client, link):
    """The article from an approved publisher's own page (feedsapp/licensed.py).
    Returns (blocks, origin, license_key); the key carries the author for the
    credit line."""
    src = licensed.match(link)
    r = client.get(link)
    if r.status_code != 200:
        raise IOError(f"HTTP {r.status_code}")
    if "html" not in (r.headers.get("Content-Type") or "html").lower():
        raise IOError("not an HTML page")
    fragment, author = licensed.find_body(r.text, src.get("select", ()))
    blocks = html_to_blocks(licensed.clean_fragment(fragment), link)
    if not src.get("images"):
        blocks = [b for b in blocks if b["t"] != "img"]
    n = text_length(blocks)
    if n < MIN_FULL_TEXT:
        raise IOError("no article text found on the page")
    if src.get("no_edits") and any("The rest is cut here" in b.get("x", "") for b in blocks):
        # The licence forbids changes, and cutting it short would be one.
        raise IOError("too long to show whole")
    key = f"licensed:{src['key']}" + (f"|{author[:200]}" if author else "")
    return blocks, link, key


def licensed_credit(license_key, link=""):
    """(credit text, licence name, licence URL) for an approved source, from a
    stored licence key ("licensed:key|author") or from the article link."""
    author = ""
    if license_key and license_key.startswith("licensed:"):
        key, _, author = license_key[9:].partition("|")
        src = licensed.by_key(key)
    else:
        src = licensed.match(link)
    if not src:
        return None
    return licensed.credit_line(src, author), src["licence"], src["licence_url"]


def get(conn, item, client=None, now=None, publisher_client=None):
    """The stored body, fetching it once for Wikipedia events, Chronicling
    America pages and approved publishers' articles. Returns a body dict or
    None."""
    body = load(conn, item["id"])
    now = now or time.time()
    if body and (body["chars"] or now - body["fetched_at"] < RETRY_AFTER):
        return body if body["chars"] else None
    kind = lazy_kind(item)
    use = publisher_client if kind == "licensed" else client
    if not kind or use is None:
        return None
    try:
        if kind == "licensed":
            blocks, origin, kind = licensed_blocks(use, item["link"])
        else:
            blocks, origin = (wikipedia_blocks if kind == "wikipedia" else chronam_blocks)(use, item["link"])
    except Exception as e:
        log.info("reader fetch failed for item %s: %s", item["id"], e)
        blocks, origin = [], item["link"]
    store(conn, item["id"], blocks, kind, origin)
    conn.commit()
    return load(conn, item["id"]) if blocks else None
