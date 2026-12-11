"""Duplicate detection: normalized URLs and near-identical titles."""
import re
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = re.compile(
    r"^(utm_.*|fbclid|gclid|dclid|mc_cid|mc_eid|ref|ref_src|cmpid|smid|"
    r"ito|ns_mchannel|ns_source|ns_campaign|ns_linkname|ns_fee|"
    r"at_medium|at_campaign|_ga|igshid|taid|ocid)$", re.I)

TITLE_SIMILARITY = 0.9


def normalize_url(url):
    """Canonical form used as the dedupe key.

    Lowercases scheme/host, drops www., default ports, fragments, tracking
    query parameters and trailing slashes, and sorts remaining parameters.
    http and https are treated as the same URL.
    """
    url = (url or "").strip()
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    for suffix in ("/index.html", "/index.htm", "/index.php"):
        if path.endswith(suffix):
            path = path[: -len(suffix)] or "/"
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not TRACKING_PARAMS.match(k)]
    query.sort()
    return urlunsplit(("http", host, path, urlencode(query), ""))


def host_of(url):
    h = (urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "edu", "ne", "or"}


def site_of(url):
    """Rough registered domain: news.bbc.co.uk -> bbc.co.uk, feeds.npr.org -> npr.org."""
    labels = host_of(url).split(".")
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def title_key(title):
    t = (title or "").lower()
    t = re.sub(r"[‘’'`\"“”]", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return t.strip()


def similar_titles(a, b, threshold=TITLE_SIMILARITY):
    ka, kb = title_key(a), title_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    return SequenceMatcher(None, ka, kb).ratio() >= threshold


def is_duplicate(conn, norm_url, title, site, lo_key, hi_key):
    """True if this URL is already stored, or a near-identical title from the
    same site is stored with a date (sort key) between lo_key and hi_key.

    Close-title matching is limited to one site on purpose: the same story
    from *different* outlets is independent coverage, which the quiz relies on.
    """
    if conn.execute("SELECT 1 FROM items WHERE norm_url = ? AND kind = 'headline'", (norm_url,)).fetchone():
        return True
    key = title_key(title)
    rows = conn.execute(
        "SELECT title_key FROM items WHERE (host = ? OR host LIKE ?) AND sort_key BETWEEN ? AND ?",
        (site, "%." + site, lo_key, hi_key)).fetchall()
    for r in rows:
        if r["title_key"] == key or SequenceMatcher(None, r["title_key"], key).ratio() >= TITLE_SIMILARITY:
            return True
    return False
