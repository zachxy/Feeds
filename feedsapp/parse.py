"""Turn raw feed bytes into a list of small item dicts.

Each item has title, link, published time, a <=300 character plain-text
summary ("dated" says whether the time came from the feed or is the fetch
time), and "content": the longest full text the publisher put in the feed
itself (content:encoded, Atom <content>, JSON Feed content_html/content_text,
or a long <description>), as raw HTML. reader.py decides whether it is a full
article worth keeping. Article pages themselves are never fetched.
"""
import calendar
import html
import json
import re
import time
from datetime import datetime

import feedparser

SUMMARY_MAX = 300
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def clean_text(s):
    if not isinstance(s, str):      # JSON fields can be numbers, lists or objects
        s = ""
    s = _TAG.sub(" ", s)
    s = html.unescape(s)
    return _WS.sub(" ", s).strip()


def truncate(s, limit=SUMMARY_MAX):
    if len(s) <= limit:
        return s
    cut = s[: limit - 1]
    if " " in cut[limit // 2:]:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,.;:-") + "…"


def _ts(struct, fallback):
    if not struct:
        return fallback
    try:
        ts = calendar.timegm(struct)
    except (TypeError, ValueError, OverflowError):
        return fallback
    # Clamp nonsense dates: never in the future, never before 1995.
    if ts > fallback + 3600 or ts < 788918400:
        return fallback
    return min(ts, fallback)


def _iso_ts(s, fallback):
    if not s:
        return fallback
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return fallback
    return _ts(dt.utctimetuple(), fallback)


def looks_like_json(body):
    return body.lstrip()[:1] in (b"{", "{")


def parse_json_feed(body, now=None):
    now = now or int(time.time())
    data = json.loads(body)
    # Other JSON (an API response, a site manifest) is not a feed.
    if not isinstance(data, dict) or not (str(data.get("version", "")).startswith("https://jsonfeed.org/")
                                          or isinstance(data.get("items"), list)):
        raise ValueError("JSON, but not a JSON Feed")
    meta = {"title": clean_text(data.get("title", "")),
            "site_url": data.get("home_page_url", "") or "",
            "description": truncate(clean_text(data.get("description", ""))),
            "lang": str(data.get("language", "") or "")}
    items = []
    for it in data.get("items", []) or []:
        if not isinstance(it, dict):
            continue
        link = it.get("url") or it.get("external_url") or ""
        title = clean_text(it.get("title", ""))
        summary = clean_text(it.get("summary", ""))
        content = it.get("content_html") or ""
        if not content and it.get("content_text"):
            content = "".join(f"<p>{html.escape(p)}</p>" for p in str(it["content_text"]).split("\n\n"))
        if not title and summary:
            title = truncate(summary, 120)
        if not link or not title:
            continue
        raw = it.get("date_published") or it.get("date_modified")
        ts = _iso_ts(raw, now)
        tags = [str(t) for t in (it.get("tags") or []) if isinstance(t, (str, int))][:10]
        items.append({"title": title, "link": link, "summary": truncate(summary),
                      "published_at": ts, "dated": bool(raw) and ts != now,
                      "content": content if isinstance(content, str) else "", "tags": tags})
    return meta, items


def parse_feed(body, now=None):
    """Return (meta, items). Raises ValueError if this is not a usable feed."""
    now = now or int(time.time())
    if looks_like_json(body):
        try:
            return parse_json_feed(body, now)
        except (ValueError, AttributeError, TypeError) as e:
            raise ValueError(f"bad JSON feed: {e}")
    d = feedparser.parse(body)
    if not d.version and not d.entries:
        raise ValueError(f"not a feed: {d.get('bozo_exception', 'unknown format')}")
    f = d.feed
    meta = {"title": clean_text(f.get("title", "")),
            "site_url": f.get("link", "") or "",
            "description": truncate(clean_text(f.get("subtitle", "") or f.get("description", ""))),
            "lang": f.get("language", "") or ""}
    if not meta["lang"]:
        # Atom puts the language in xml:lang on the root element.
        m = re.search(rb"<feed\b[^>]*\bxml:lang=[\"']([A-Za-z_-]+)", body[:2000] if isinstance(body, bytes)
                      else body[:2000].encode("utf-8", "ignore"))
        meta["lang"] = m.group(1).decode() if m else ""
    items = []
    for e in d.entries:
        link = e.get("link", "")
        title = clean_text(e.get("title", ""))
        raw_summary = e.get("summary", "") or ""
        summary = clean_text(raw_summary)
        content = max([c.get("value", "") or "" for c in e.get("content", []) or []] + [raw_summary],
                      key=lambda v: len(clean_text(v)))
        if summary == title:
            summary = ""
        if not title and summary:
            title = truncate(summary, 120)
        if not link or not title:
            continue
        struct = e.get("published_parsed") or e.get("updated_parsed")
        ts = _ts(struct, now)
        tags = [(t.get("term") or t.get("label") or "") for t in (e.get("tags") or [])][:10]
        items.append({"title": title, "link": link, "summary": truncate(summary),
                      "published_at": ts, "dated": bool(struct) and ts != now, "content": content,
                      "tags": tags})
    return meta, items
