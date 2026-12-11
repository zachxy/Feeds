"""Find a site's feed from its home page."""
from html.parser import HTMLParser
from urllib.parse import urljoin

import requests

from .parse import parse_feed
from .polite import RobotsDisallowed

FEED_TYPES = {"application/rss+xml", "application/atom+xml",
              "application/feed+json", "application/json", "text/xml",
              "application/xml", "application/rdf+xml"}
COMMON_PATHS = ["/feed", "/rss", "/rss.xml", "/atom.xml", "/feed.xml", "/index.xml", "/feed.json"]


class _LinkFinder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        rels = a.get("rel", "").lower().split()
        if "alternate" in rels and a.get("type", "").lower().split(";")[0].strip() in FEED_TYPES and a.get("href"):
            self.found.append(a["href"])


def feed_links_in_html(html, base_url):
    """All <link rel="alternate"> feed URLs in a page, made absolute, in order."""
    p = _LinkFinder()
    try:
        p.feed(html)
    except Exception:
        pass
    seen, out = set(), []
    for href in p.found:
        u = urljoin(base_url, href)
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _is_feed(client, url):
    try:
        r = client.get(url)
    except (requests.RequestException, IOError, RobotsDisallowed):
        return None
    if r.status_code != 200:
        return None
    try:
        meta, items = parse_feed(r.content)
    except ValueError:
        return None
    return meta if items or meta.get("title") else None


def discover(client, site_url):
    """Return (feed_url, meta) for a site, or (None, None).

    Tries the URL itself (it may already be a feed), then <link rel="alternate">
    tags on the page, then common paths."""
    if not site_url.startswith(("http://", "https://")):
        site_url = "https://" + site_url
    try:
        r = client.get(site_url)
    except (requests.RequestException, IOError, RobotsDisallowed):
        r = None
    candidates = []
    if r is not None and r.status_code == 200:
        try:
            meta, items = parse_feed(r.content)
            if items:
                return r.url, meta
        except ValueError:
            pass
        candidates += feed_links_in_html(r.text, r.url)
    root = site_url.rstrip("/")
    candidates += [root + p for p in COMMON_PATHS]
    for c in dict.fromkeys(candidates):
        meta = _is_feed(client, c)
        if meta is not None:
            if not meta.get("site_url"):
                meta["site_url"] = site_url
            return c, meta
    return None, None
