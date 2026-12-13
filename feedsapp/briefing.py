"""The daily briefing shown at /today: the few stories worth knowing, and
small talk for sports, music and the rest, with links to the stored items
each story came from.

A briefing is JSON:

    {"title": "...", "intro": "...", "note": "...",
     "sections": [{"heading": "Need to know", "kind": "need" | "talk",
                   "stories": [{"title": "...",
                                "paragraphs": ["..."],
                                "bullets": ["..."],
                                "say": "if it comes up: ...",
                                "sources": [162501, "title text", ...]}]}]}

Text is plain (escaped on the page). Sources are item ids, or text found in
a stored headline's title; they are turned into item ids when saved, and
satire or opinion items are never kept as sources.
"""
import json
import re

from . import db

MAX_SOURCES = 8
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}$")


class BriefingError(ValueError):
    pass


def _text(v, field, limit=4000):
    if not isinstance(v, str):
        raise BriefingError(f"{field} must be text")
    v = v.strip()
    if len(v) > limit:
        raise BriefingError(f"{field} is longer than {limit} characters")
    return v


def validate(content):
    """Check the shape and return a clean copy."""
    if not isinstance(content, dict):
        raise BriefingError("a briefing is a JSON object")
    out = {k: _text(content.get(k, ""), k, 500) for k in ("title", "intro", "note")}
    sections = content.get("sections")
    if not isinstance(sections, list) or not sections:
        raise BriefingError("sections must be a non-empty list")
    out["sections"] = []
    for si, sec in enumerate(sections):
        where = f"section {si + 1}"
        if not isinstance(sec, dict):
            raise BriefingError(f"{where} must be an object")
        kind = sec.get("kind", "talk")
        if kind not in ("need", "talk"):
            raise BriefingError(f"{where}: kind must be need or talk")
        stories = []
        for ti, st in enumerate(sec.get("stories") or []):
            w = f"{where}, story {ti + 1}"
            if not isinstance(st, dict):
                raise BriefingError(f"{w} must be an object")
            story = {"title": _text(st.get("title", ""), f"{w} title", 300),
                     "paragraphs": [_text(p, f"{w} paragraph") for p in st.get("paragraphs") or []],
                     "bullets": [_text(b, f"{w} bullet", 1000) for b in st.get("bullets") or []],
                     "say": _text(st.get("say", ""), f"{w} say", 600),
                     "sources": list(st.get("sources") or [])[:MAX_SOURCES]}
            if not story["title"]:
                raise BriefingError(f"{w} needs a title")
            for s in story["sources"]:
                if not isinstance(s, (int, str)) or isinstance(s, bool):
                    raise BriefingError(f"{w}: a source is an item id or title text")
            stories.append(story)
        out["sections"].append({"heading": _text(sec.get("heading", ""), f"{where} heading", 200),
                                "kind": kind, "stories": stories})
    return out


def resolve_sources(conn, content):
    """Turn each story's sources into item ids. Returns the text sources
    that matched nothing (to report), and drops satire and opinion."""
    missing = []
    for sec in content["sections"]:
        for st in sec["stories"]:
            ids = []
            for s in st["sources"]:
                if isinstance(s, int):
                    row = conn.execute("SELECT id, category FROM items WHERE id = ?", (s,)).fetchone()
                else:
                    like = "%" + s.replace("%", "").replace("_", "") + "%"
                    row = conn.execute("SELECT id, category FROM items WHERE kind = 'headline'"
                                       " AND title LIKE ? ORDER BY id DESC LIMIT 1", (like,)).fetchone()
                if not row:
                    missing.append(str(s))
                elif row["category"] in ("satire", "opinion"):
                    missing.append(f"{s} (left out: {row['category']})")
                elif row["id"] not in ids:
                    ids.append(row["id"])
            st["sources"] = ids
    return missing


def save(conn, brief_date, content, made_by="hand"):
    if not DATE_RE.match(brief_date or ""):
        raise BriefingError("the date must look like 2026-12-13")
    content = validate(content)
    missing = resolve_sources(conn, content)
    body = json.dumps(content, ensure_ascii=False)
    conn.execute("DELETE FROM briefings WHERE brief_date = ?", (brief_date,))
    conn.execute("INSERT INTO briefings (brief_date, content, made_by, created_at) VALUES (?,?,?,?)",
                 (brief_date, body, made_by, db.now()))
    conn.commit()
    return missing


def load(conn, brief_date=None):
    """(date, content, made_by) for a date, or the latest one; None if none."""
    if brief_date:
        row = conn.execute("SELECT * FROM briefings WHERE brief_date = ?", (brief_date,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM briefings ORDER BY brief_date DESC LIMIT 1").fetchone()
    if not row:
        return None
    return row["brief_date"], json.loads(row["content"]), row["made_by"]


def dates(conn, limit=60):
    return [r[0] for r in conn.execute(
        "SELECT brief_date FROM briefings ORDER BY brief_date DESC LIMIT ?", (limit,))]


def source_rows(conn, content):
    """{item id: row} for every source in the briefing, in one query."""
    ids = sorted({i for sec in content["sections"] for st in sec["stories"] for i in st["sources"]})
    out = {}
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        for r in conn.execute(
                "SELECT i.id, i.title, i.link, i.source_name, f.title AS feed_title FROM items i"
                " LEFT JOIN feeds f ON f.id = i.feed_id WHERE i.id IN (%s)" % ",".join("?" * len(chunk)),
                chunk):
            out[r["id"]] = r
    return out
