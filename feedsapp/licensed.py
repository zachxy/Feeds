"""Approved sources: publishers whose licence lets Feeds show whole articles.

For an item whose link is on one of these sites, the reader page fetches the
article from the publisher (robots.txt respected, 10 s per host), keeps only
the article text as plain paragraphs, and shows the credit line the licence
asks for, next to a link to the original.

Every other site still gets only the headline, the stored summary and a link.
Big news outlets (BBC, CNN, Reuters, AP, NYT, ...) do not allow republishing
and are deliberately not here.

Licences and republishing rules change: check each publisher's current terms
before relying on this list, and turn a source off with APPROVED_SOURCES_OFF
(comma-separated keys) or by setting "enabled": False below.

Fields:
  key, name, site, category  as for any feed
  hosts      link hosts that count as this publisher
  feeds      known feed URLs (empty -> found on the site with discover())
  licence    short licence name; licence_url links to its text
  credit     the credit line, with {author}, {name}, {url} filled in
  no_edits   the licence forbids changes (CC BY-ND, "do not edit"): an article
             too long to show whole is not shown at all, rather than cut short
  images     show the article's images; off where photos often come from
             agencies the licence does not cover
  select     where the article body is: (attribute, value) pairs or tag names,
             tried in order; the generic text-density search runs if none match
"""
import os
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

SOURCES = [
    {
        "key": "theconversation", "name": "The Conversation", "category": "news",
        "site": "https://theconversation.com/us", "hosts": ["theconversation.com"],
        "feeds": ["https://theconversation.com/us/articles.atom"],
        "licence": "CC BY-ND 4.0", "licence_url": "https://creativecommons.org/licenses/by-nd/4.0/",
        "credit": "{author}. This article is republished from The Conversation under a "
                  "Creative Commons license (CC BY-ND 4.0).",
        "no_edits": True, "images": False,
        "select": [("itemprop", "articleBody"), ("class", "content-body"), "article"],
    },
    {
        "key": "kffhealthnews", "name": "KFF Health News", "category": "news",
        "site": "https://kffhealthnews.org/", "hosts": ["kffhealthnews.org"],
        "feeds": ["https://kffhealthnews.org/feed/"],
        "licence": "CC BY-NC-ND 4.0 (non-commercial)",
        "licence_url": "https://creativecommons.org/licenses/by-nc-nd/4.0/",
        "credit": "{author}, KFF Health News. Republished under CC BY-NC-ND 4.0 and "
                  "KFF Health News' republishing guidelines.",
        "no_edits": True, "images": False,
        "select": [("class", "entry-content"), ("itemprop", "articleBody"), "article"],
    },
    {
        "key": "globalvoices", "name": "Global Voices", "category": "news",
        "site": "https://globalvoices.org/", "hosts": ["globalvoices.org"],
        "feeds": ["https://globalvoices.org/feed/"],
        "licence": "CC BY 3.0", "licence_url": "https://creativecommons.org/licenses/by/3.0/",
        "credit": "{author}, Global Voices. Licensed under CC BY 3.0.",
        "no_edits": False, "images": True,
        "select": [("class", "entry"), ("class", "entry-content"), "article"],
    },
    {
        "key": "wikinews", "name": "Wikinews", "category": "news",
        "site": "https://en.wikinews.org/wiki/Main_Page", "hosts": ["en.wikinews.org"],
        "feeds": [],
        "licence": "CC BY 2.5", "licence_url": "https://creativecommons.org/licenses/by/2.5/",
        "credit": "From Wikinews, the free news source. Licensed under CC BY 2.5.",
        "no_edits": False, "images": True,
        "select": [("class", "mw-parser-output")],
    },
    {
        "key": "nasa", "name": "NASA", "category": "science",
        "site": "https://www.nasa.gov/", "hosts": ["www.nasa.gov", "nasa.gov"],
        "feeds": ["https://www.nasa.gov/news-release/feed/"],
        "licence": "Public domain (US government work)",
        "licence_url": "https://www.nasa.gov/nasa-brand-center/images-and-media/",
        "credit": "NASA. Public domain as a work of the US government; NASA does not endorse this site.",
        "no_edits": False, "images": True,
        "select": [("class", "entry-content"), "article", "main"],
    },
    {
        "key": "nih", "name": "NIH News Releases", "category": "science",
        "site": "https://www.nih.gov/news-events/news-releases", "hosts": ["www.nih.gov", "nih.gov"],
        "feeds": ["https://www.nih.gov/news-releases/feed.xml"],
        "licence": "Public domain (US government work)",
        "licence_url": "https://www.nih.gov/web-policies-notices",
        "credit": "National Institutes of Health. Public domain as a work of the US government.",
        "no_edits": False, "images": False,
        "select": [("class", "field--name-body"), ("class", "node__content"), "article", "main"],
    },
]


def enabled_sources():
    off = {k.strip() for k in os.environ.get("APPROVED_SOURCES_OFF", "").split(",") if k.strip()}
    return [s for s in SOURCES if s.get("enabled", True) and s["key"] not in off]


def match(link):
    """The approved source an article link belongs to, or None."""
    host = (urlsplit(link or "").hostname or "").lower()
    if not host or not (link or "").lower().startswith("https://"):
        return None
    for s in enabled_sources():
        if host in s["hosts"]:
            return s
    return None


def by_key(key):
    return next((s for s in SOURCES if s["key"] == key), None)


# ------------------------------------------------------------ finding the body

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
        "source", "track", "wbr"}
CONTAINERS = {"div", "article", "section", "main", "td"}
NOISE = re.compile(r"(^|[\s_-])(share|social|related|newsletter|promo|advert|ad-|subscribe|comments?"
                   r"|footer|sidebar|byline|breadcrumb|tags|nav|menu|popup|modal|signup|donate|"
                   r"recirc|most-read|caption-credit)($|[\s_-])", re.I)


class _Finder(HTMLParser):
    """Records each container element's span in the page and how much
    paragraph text it holds, plus the author meta tags."""

    def __init__(self, select):
        super().__init__(convert_charrefs=True)
        self.select = select
        self.stack = []          # [tag, start_offset, attrs, p_chars]
        self.found = []          # (start, end, p_chars, selector_rank, tag)
        self.in_p = 0
        self.author = []
        self._lines = None

    def feed_page(self, html):
        self._lines = [0]
        for line in html.splitlines(keepends=True):
            self._lines.append(self._lines[-1] + len(line))
        self.feed(html)
        self.close()

    def _offset(self):
        line, col = self.getpos()
        return self._lines[line - 1] + col

    def _rank(self, tag, attrs):
        for i, sel in enumerate(self.select):
            if isinstance(sel, str):
                if tag == sel:
                    return i
            else:
                name, value = sel
                have = (attrs.get(name) or "")
                if value in (have.split() if name == "class" else [have]):
                    return i
        return None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (a.get("name") or a.get("property") or "").lower() in (
                "author", "article:author", "parsely-author", "sailthru.author"):
            c = (a.get("content") or "").strip()
            if c and not c.startswith("http") and c not in self.author:
                self.author.append(c)
        if tag in VOID:
            return
        if tag == "p":
            self.in_p += 1
        self.stack.append([tag, self._offset(), a, 0])

    def handle_endtag(self, tag):
        if tag in VOID or not any(e[0] == tag for e in self.stack):
            return
        end = None
        while self.stack:
            t, start, a, chars = self.stack.pop()
            if t == "p":
                self.in_p = max(0, self.in_p - 1)
            if end is None:
                # The end tag's own end: find '>' after the current position.
                end = self._offset()
            if t in CONTAINERS or self._rank(t, a) is not None:
                self.found.append((start, end, chars, self._rank(t, a), t))
            if self.stack:
                self.stack[-1][3] += chars
            if t == tag:
                break

    def handle_data(self, data):
        if self.in_p and self.stack:
            self.stack[-1][3] += len(data.strip())


def find_body(html, select=()):
    """(html_fragment, author) for the article body. Prefers the first
    selector that matches an element with real text; otherwise the container
    with the most paragraph text."""
    f = _Finder(list(select))
    try:
        f.feed_page(html)
    except Exception:
        return "", ""
    author = " and ".join(f.author[:3])
    hits = [x for x in f.found if x[3] is not None and x[2] >= 200]
    if hits:
        best = min(hits, key=lambda x: (x[3], -x[2]))
        biggest = max(hits, key=lambda x: x[2])
        # A small box (a note, a policy blurb) can share the article's
        # markers; prefer the element that holds most of the text.
        if best[2] < 0.4 * biggest[2]:
            best = biggest
    else:
        cands = [x for x in f.found if x[4] in CONTAINERS]
        if not cands:
            return "", author
        best = max(cands, key=lambda x: x[2])
    return html[best[0]:best[1]], author


class _Strip(HTMLParser):
    """Rebuilds a fragment without navigation, sharing, related-links and
    similar blocks, so only the article text reaches html_to_blocks."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out, self.skip = [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        noisy = tag in ("nav", "aside", "footer", "header", "form", "button") or \
            NOISE.search(" ".join([a.get("class") or "", a.get("id") or "", a.get("role") or ""]))
        if tag not in VOID and (self.skip or noisy):
            self.skip.append(tag)
            return
        if self.skip:
            return
        keep = {k: v for k, v in attrs if k in ("src", "data-src", "alt", "width", "height", "srcset")}
        attr = "".join(f' {k}="{(v or "").replace(chr(34), "&quot;")}"' for k, v in keep.items())
        self.out.append(f"<{tag}{attr}>")

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)

    def handle_entityref(self, name):
        if not self.skip:
            self.out.append(f"&{name};")

    def handle_charref(self, name):
        if not self.skip:
            self.out.append(f"&#{name};")


def clean_fragment(fragment):
    s = _Strip()
    s.feed(fragment)
    s.close()
    return "".join(s.out)


def credit_line(source, author=""):
    who = author or source["name"]
    text = source["credit"].format(author=who, name=source["name"])
    # "{author}, KFF Health News" with no author would repeat the name.
    return text.replace(f"{source['name']}, {source['name']}", source["name"])
