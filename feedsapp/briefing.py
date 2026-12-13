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
            if st.get("key"):
                story["key"] = _text(st["key"], f"{w} key", 40)
            if "written" in st:
                story["written"] = bool(st["written"])
            if not story["title"]:
                raise BriefingError(f"{w} needs a title")
            for s in story["sources"]:
                if not isinstance(s, (int, str)) or isinstance(s, bool):
                    raise BriefingError(f"{w}: a source is an item id or title text")
            stories.append(story)
        section = {"heading": _text(sec.get("heading", ""), f"{where} heading", 200),
                   "kind": kind, "stories": stories}
        if isinstance(sec.get("limit"), int) and sec["limit"] > 0:
            section["limit"] = sec["limit"]
        out["sections"].append(section)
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


def reading_segments(content):
    """The briefing as plain text, one segment per story, for the speed
    reader (/today/read): [{"section", "title", "text"}]."""
    out = []
    for sec in content["sections"]:
        for st in sec["stories"][:sec.get("limit") or 99]:
            parts = [st["title"]] + st["paragraphs"] + st["bullets"]
            if st.get("say"):
                parts.append(f"If it comes up: {st['say']}")
            text = " ".join(p.strip() for p in parts if p.strip())
            srcs = st.get("sources") or []
            out.append({"section": sec["heading"], "title": st["title"], "text": text,
                        "link": f"/i/{srcs[0]}" if srcs else "", "meta": "", "satire": False})
    return out


def source_rows(conn, content):
    """{item id: row} for every source in the briefing, in one query."""
    ids = sorted({i for sec in content["sections"] for st in sec["stories"] for i in st["sources"]})
    out = {}
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        for r in conn.execute(
                "SELECT i.id, i.title, i.link, i.source_name, f.title AS feed_title FROM items i"
                " LEFT JOIN feeds f ON f.id = i.feed_id WHERE i.id IN (%s)" % ",".join("?" * len(chunk)),  # values are ? parameters  # nosec B608
                chunk):
            out[r["id"]] = r
    return out


# ---------------------------------------------------------------- made automatically
#
# Each morning (6:00 local) a briefing is drafted from the stories the most
# outlets covered: no AI needed, so it always appears, using the outlets' own
# headlines and summaries. When the Claude API is set up, each story is then
# rewritten into a short summary (and, for small talk, a line to say), a few
# at a time and saved as it goes, so a run that is cut off loses nothing.
# A briefing written by hand is never replaced.

import logging  # noqa: E402
import time  # noqa: E402
from collections import Counter  # noqa: E402

from .dedupe import site_of  # noqa: E402

log = logging.getLogger(__name__)

HOURS = 36
MAX_ITEMS = 8000               # newest headlines looked at; grouping is quadratic
NEED_TOPICS = {"politics", "world", "business", "health", "environment", "science", ""}
NEED_COUNT = 7
# (topic, heading, how many, fewest outlets)
# (single-outlet picks were mostly noise: shopping, misfiled stories)
TALK = [("sports", "Sports", 4, 2), ("music", "Music", 2, 2), ("entertainment", "Film & TV", 2, 2),
        ("tech", "Tech", 2, 2), ("fashion", "Fashion & beauty", 1, 2), ("food", "Food", 1, 2)]
SPARE = 2                      # extra stories per section, in case the writer skips some
WORKERS = 5
CALL_SECONDS = 75
LOCK_SECONDS = 6 * 60
# Small talk never makes light of these; they can still be need-to-know.
TRAGEDY = re.compile(
    r"\b(kill(s|ed|ing)?|dead|death(s)?|dies|died|dying|shooting|gunman|shot dead|massacre|"
    r"murder(s|ed)?|terror(ist|ism)?|bomb(ing|s|ed)?|hostage(s)?|genocide|suicide|rape(d)?|"
    r"stab(bed|bing)?|airstrike(s)?|earthquake|tsunami|famine|overdose)\b", re.I)
# Lists, guides and shopping, not news.
FLUFF = re.compile(
    r"\b(best|ranked|ranking|ways to|things to|how to|where to watch|watch .{0,30}free|"
    r"live (score|stream|updates|results|blog)|deals?|on sale|predictions?|what time|tv channel|"
    r"binge|to stream|start time|quiz|horoscope|crossword|wordle|livestreams?|save up to|"
    r"shoppers|when and where to|how to see|gift guide)\b", re.I)


def _items(conn, now):
    from .quiz import OPINION
    rows = conn.execute(
        "SELECT i.id, i.title, i.summary, i.link, i.published_at, i.topic, i.category, i.lang,"
        " f.title AS feed_title FROM items i JOIN feeds f ON f.id = i.feed_id"
        " WHERE i.source = 'feed' AND i.kind = 'headline' AND i.published_at >= ?"
        " AND i.category NOT IN ('satire', 'opinion') AND f.category NOT IN ('satire', 'opinion')"
        " AND f.needs_review = 0 AND i.lang IN ('en', 'und')"
        " ORDER BY i.published_at DESC LIMIT ?", (now - HOURS * 3600, MAX_ITEMS)).fetchall()
    return [r for r in rows if not OPINION.search(r["title"])]


def _topic(group):
    t = Counter(r["topic"] for r in group if r["topic"]).most_common(1)
    if t:
        return t[0][0]
    c = Counter(r["category"] for r in group).most_common(1)[0][0]
    return c if c in ("sports", "tech", "science", "business") else ""


def _sources(group, n=MAX_SOURCES):
    """Item ids, one per outlet first."""
    out, seen = [], set()
    for r in group:
        s = site_of(r["link"])
        if s not in seen:
            seen.add(s)
            out.append(r["id"])
    for r in group:
        if len(out) >= n:
            break
        if r["id"] not in out:
            out.append(r["id"])
    return out[:n]


def _plain_story(group):
    """The story in the outlets' own words: the headline with the fullest
    summary, and other outlets' headlines as extra lines."""
    best = max(group, key=lambda r: (len(r["summary"] or ""), -r["id"]))
    others, seen = [], {best["title"].lower()}
    for r in group:
        t = r["title"].strip()
        if t.lower() not in seen and site_of(r["link"]) != site_of(best["link"]):
            seen.add(t.lower())
            others.append(f"{r['feed_title'] or site_of(r['link'])}: {t}")
        if len(others) >= 2:
            break
    return {"title": best["title"].strip(), "paragraphs": [best["summary"]] if best["summary"] else [],
            "bullets": others, "say": "", "sources": _sources(group), "written": False,
            "key": f"s{min(r['id'] for r in group)}"}


def pick(conn, now=None):
    """Sections of story groups for a new briefing: [(heading, kind, limit, [group])]."""
    from .quiz import cluster
    now = now or db.now()
    groups = cluster(_items(conn, now))
    used, sections = set(), []

    def fits(g, need_sites):
        sites = len({site_of(r["link"]) for r in g})
        fluff = sum(1 for r in g if FLUFF.search(r["title"]))
        return sites >= need_sites and fluff * 2 <= len(g)

    need = []
    for i, g in enumerate(groups):
        if len(need) >= NEED_COUNT + SPARE:
            break
        if _topic(g) in NEED_TOPICS and fits(g, 2):
            need.append(g)
            used.add(i)
    sections.append(("Need to know", "need", NEED_COUNT, need))
    for topic, heading, count, min_sites in TALK:
        picked = []
        for i, g in enumerate(groups):
            if len(picked) >= count + (SPARE if count > 1 else 1):
                break
            if i in used or _topic(g) != topic or not fits(g, min_sites):
                continue
            if any(TRAGEDY.search(r["title"]) for r in g):
                continue
            picked.append(g)
            used.add(i)
        if picked:
            sections.append((heading, "talk", count, picked))
    return sections


def draft(conn, brief_date, now=None):
    """Save a briefing for the date from the outlets' own words, unless one
    exists. Returns True if one was made."""
    if conn.execute("SELECT 1 FROM briefings WHERE brief_date = ?", (brief_date,)).fetchone():
        return False
    sections = pick(conn, now)
    if not any(s[3] for s in sections):
        return False
    content = {"title": "", "intro": "", "note": "", "sections": []}
    for heading, kind, limit, groups in sections:
        content["sections"].append({"heading": heading, "kind": kind, "limit": limit,
                                    "stories": [_plain_story(g) for g in groups]})
    conn.execute("INSERT INTO briefings (brief_date, content, made_by, created_at) VALUES (?,?,?,?)",
                 (brief_date, json.dumps(content, ensure_ascii=False), "auto", db.now()))
    conn.commit()
    return True


STORY_SCHEMA = {
    "type": "object",
    "properties": {
        "skip": {"type": "boolean"},
        "title": {"type": "string"},
        "paragraphs": {"type": "array", "items": {"type": "string"}},
        "bullets": {"type": "array", "items": {"type": "string"}},
        "say": {"type": "string"},
    },
    "required": ["skip", "title", "paragraphs", "bullets", "say"],
    "additionalProperties": False,
}

SYSTEM = """You write one story for a neutral daily news briefing, read by someone who wants to know what happened and not seem out of touch.

Use only facts stated in the headlines and summaries you are given. Never add outside facts, names, numbers, results or background, even if you believe them. When something a reader would want is not in the text (a final score, how bad an injury is, what happens next), say it is not reported yet rather than guessing. Where outlets disagree on a number, give the range.

Write plain, friendly English:
- title: one short sentence saying what happened, ending with a full stop.
- paragraphs: one or two short paragraphs, together under 120 words.
- bullets: up to four short extra details that matter, such as injuries, who is out, what is next, notable reactions. Empty if there are none.
- say: for small talk only, one casual, neutral sentence someone could say about it in conversation. Leave it empty for need-to-know stories and for anything involving deaths, violence, disasters or illness.

No opinions on politics or people, no jokes about suffering, no sensational words. Set skip to true (and leave the rest empty) if the headlines are not about one clear news story: a list, a guide, shopping, an advert, or several unrelated stories."""


def story_prompt(conn, story, kind):
    rows = source_rows(conn, {"sections": [{"stories": [story]}]})
    lines = [f"Section: {'need to know' if kind == 'need' else 'small talk'}", "Headlines and summaries:"]
    for i in story["sources"]:
        r = rows.get(i)
        if not r:
            continue
        summ = conn.execute("SELECT summary FROM items WHERE id = ?", (i,)).fetchone()[0] or ""
        lines.append(f"- {r['feed_title'] or r['source_name'] or 'outlet'}: {r['title']}"
                     + (f" | {summ}" if summ else ""))
    return "\n".join(lines)


def default_ask(prompt):
    from . import llm
    return llm.ask_json(SYSTEM, prompt, STORY_SCHEMA, effort="low", max_tokens=2000)


def _clean_written(out, kind, tragic):
    """Check what the writer gave back; raise ValueError if unusable."""
    if not isinstance(out, dict):
        raise ValueError("not an object")
    if out.get("skip"):
        return None
    story = {"title": str(out.get("title", "")).strip()[:300],
             "paragraphs": [str(p).strip()[:1500] for p in out.get("paragraphs") or [] if str(p).strip()][:3],
             "bullets": [str(b).strip()[:500] for b in out.get("bullets") or [] if str(b).strip()][:5],
             "say": str(out.get("say", "")).strip()[:400]}
    if not story["title"] or not story["paragraphs"]:
        raise ValueError("no title or text")
    if kind == "need" or tragic:
        story["say"] = ""
    return story


def _fatal(err):
    """Errors that will not go away within this run (no credit, bad key)."""
    s = str(err).lower()
    return any(w in s for w in ("credit balance", "authentication", "invalid x-api-key",
                                "permission", "api error 401", "api error 403"))


AI_BLOCK_SECONDS = 3 * 3600


def block_ai(conn):
    """Remember that the API refused for a reason that won't pass soon (no
    credit, bad key), so the next few hours' runs don't keep trying."""
    db.set_meta(conn, "ai_blocked_at", str(int(time.time())))


def ai_blocked(conn):
    at = db.get_meta(conn, "ai_blocked_at", "")
    return bool(at) and time.time() - int(at) < AI_BLOCK_SECONDS


def write(conn, brief_date, ask=None, deadline=None):
    """Rewrite the briefing's unwritten stories with the AI writer, a few at
    a time, saving after each. Returns a short status for the run log."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    row = conn.execute("SELECT content, made_by FROM briefings WHERE brief_date = ?",
                       (brief_date,)).fetchone()
    if not row or row["made_by"] != "auto":
        return "nothing to write"
    lock = db.get_meta(conn, f"brief_lock:{brief_date}", "")
    if lock and time.time() - float(lock) < LOCK_SECONDS:
        return "another run is writing it"
    db.set_meta(conn, f"brief_lock:{brief_date}", str(time.time()))
    ask = ask or default_ask
    content = json.loads(row["content"])
    todo = [(si, st["key"]) for si, sec in enumerate(content["sections"])
            for st in sec["stories"][:sec.get("limit", 99) + SPARE] if not st.get("written")]
    prompts = {}
    for si, key in todo:
        sec = content["sections"][si]
        st = next(s for s in sec["stories"] if s.get("key") == key)
        prompts[key] = (si, story_prompt(conn, st, sec["kind"]),
                        bool(TRAGEDY.search(st["title"] + " " + " ".join(st["paragraphs"]))))
    done = errors = 0
    last_error = ""
    stop = False

    def time_left():
        return deadline is None or time.time() < deadline - CALL_SECONDS

    def one(key):
        return key, ask(prompts[key][1])

    def save():
        conn.execute("UPDATE briefings SET content = ? WHERE brief_date = ?",
                     (json.dumps(content, ensure_ascii=False), brief_date))
        conn.commit()

    keys = [k for _, k in todo]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        pending = set()
        while (keys or pending) and not stop:
            while keys and len(pending) < WORKERS and time_left():
                pending.add(pool.submit(one, keys.pop(0)))
            if not pending:
                break
            fut = next(as_completed(pending))
            pending.discard(fut)
            try:
                key, out = fut.result()
                si, _, tragic = prompts[key]
                sec = content["sections"][si]
                st = next(s for s in sec["stories"] if s.get("key") == key)
                written = _clean_written(out, sec["kind"], tragic)
                if written is None:
                    sec["stories"].remove(st)
                else:
                    st.update(written, written=True)
                done += 1
                save()
            except Exception as e:   # one story's failure doesn't stop the rest
                errors += 1
                last_error = f"{type(e).__name__}: {e}"[:300]
                log.warning("briefing story failed: %s", last_error)
                if _fatal(e):
                    stop = True
                    keys = []
                    block_ai(conn)
        for fut in pending:
            fut.cancel()
    # Finished once every story that can be shown is written.
    left = sum(1 for sec in content["sections"] for st in sec["stories"][:sec.get("limit", 99)]
               if not st.get("written"))
    if not left:
        for sec in content["sections"]:
            sec["stories"] = sec["stories"][:sec.get("limit", 99)]
        conn.execute("UPDATE briefings SET content = ?, made_by = 'ai' WHERE brief_date = ?",
                     (json.dumps(content, ensure_ascii=False), brief_date))
        conn.commit()
    db.set_meta(conn, f"brief_lock:{brief_date}", "")
    status = f"{done} written, {left} to go" + (f", {errors} errors (last: {last_error})" if errors else "")
    db.set_meta(conn, f"brief_status:{brief_date}", status)
    return status


def make(conn, brief_date, ask=None, deadline=None, use_ai=None):
    """Draft today's briefing if missing, then write what the AI can."""
    from . import llm
    made = draft(conn, brief_date)
    if use_ai is None:
        use_ai = ask is not None or llm.available()
    if use_ai and ask is None and ai_blocked(conn):
        status = "AI refused recently (no credit or bad key): outlets' own words for now"
    elif use_ai:
        status = write(conn, brief_date, ask, deadline)
    else:
        status = "no AI configured: outlets' own words"
    return ("drafted; " if made else "") + status
