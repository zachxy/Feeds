"""Reusable OPML importer."""
import html
import re
import xml.etree.ElementTree as ET

import defusedxml.ElementTree as SafeET

from . import categorize, db
from .dedupe import site_of


def parse_opml(text):
    """Yield dicts {url, title, site_url, description, label} for every feed
    outline. `label` is the title of the nearest enclosing folder outline,
    which is the list's own category when it has one."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    try:
        root = SafeET.fromstring(text.encode("utf-8"))
    except ET.ParseError:
        # Many hand-made OPML files contain bare '&'. Escape those and retry.
        fixed = re.sub(r"&(?!(?:[a-zA-Z]+|#\d+|#x[0-9a-fA-F]+);)", "&amp;", text)
        try:
            root = SafeET.fromstring(fixed.encode("utf-8"))
        except ET.ParseError:
            return _parse_lenient(text)
    body = root.find("body")
    if body is None:
        return []
    out = []

    def walk(node, label):
        for o in node.findall("outline"):
            url = o.get("xmlUrl") or o.get("xmlurl")
            if url:
                out.append({
                    "url": url.strip(),
                    "title": (o.get("title") or o.get("text") or "").strip(),
                    "site_url": (o.get("htmlUrl") or o.get("htmlurl") or "").strip(),
                    "description": (o.get("description") or "").strip()[:300],
                    "label": label,
                })
            else:
                walk(o, (o.get("title") or o.get("text") or "").strip() or label)

    walk(body, "")
    return out


_ATTR = r'\b{0}="(.*?)"(?=\s+[a-zA-Z]+=|\s*/?>)'


def _attr(tag, name):
    m = re.search(_ATTR.format(name), tag, re.I)
    return html.unescape(m.group(1)).strip() if m else ""


def _parse_lenient(text):
    """Line-by-line fallback for OPML that isn't valid XML (e.g. raw quotes
    inside attribute values)."""
    out, label = [], ""
    for tag in re.findall(r"<outline\b[^\n]*?/?>", text, re.I):
        url = _attr(tag, "xmlUrl")
        title = _attr(tag, "title") or _attr(tag, "text")
        if not url:
            label = title or label
            continue
        out.append({"url": url, "title": title, "site_url": _attr(tag, "htmlUrl"),
                    "description": _attr(tag, "description")[:300], "label": label})
    return out


def import_entries(conn, entries, source_list, category=None, region="", guess=True):
    """Add feeds. Category priority: explicit `category` argument, the
    list's own label, then an LLM/heuristic guess flagged for review.
    Returns number of new feeds."""
    added = 0
    satire = categorize.satire_domains(conn)
    for e in entries:
        cat, src, review = category, "list", 0
        if site_of(e["url"]) in satire or (e.get("site_url") and site_of(e["site_url"]) in satire):
            cat = "satire"  # known satire site: always labeled, whatever the list says
        if not cat:
            cat = categorize.from_label(e.get("label", ""))
        if not cat:
            if guess:
                cat, src = categorize.guess(e["title"], e.get("description", ""), e["url"])
            else:
                cat, src = categorize.heuristic(e["title"], e.get("description", "")), "heuristic"
            review = 1
        _, created = db.upsert_feed(
            conn, e["url"], e["title"], e.get("site_url", ""), e.get("description", ""),
            cat, src, review, source_list, region)
        added += created
    return added


def import_opml(conn, text, source_list, category=None, region="", guess=True):
    return import_entries(conn, parse_opml(text), source_list, category, region, guess)
