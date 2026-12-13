"""Optional English translations of foreign-language items, through a free
machine-translation service (no AI):

- DeepL API Free, when DEEPL_API_KEY is set (500,000 characters a month,
  free account at deepl.com/pro-api; the best French).
- LibreTranslate, when LIBRETRANSLATE_URL is set (self-hosted, no limit;
  LIBRETRANSLATE_API_KEY if the server wants one).
- Otherwise MyMemory (api.mymemory.translated.net), which needs no account
  but allows only about 5,000 characters a day.

A daily character budget (TRANSLATE_DAILY_CHARS, default set per service)
keeps the site inside the free limits. The scheduled work translates the
titles of recent foreign-language headlines from followed-area sources;
article pages can be translated on request (title, summary and the start of
the stored article text, as far as the day's budget allows). Translations
are kept and marked as machine translations wherever they are shown. When
the budget is used up the page offers a Google Translate link instead.
"""
import json
import logging
import os
import time

import requests

from . import config, db

log = logging.getLogger("feeds.translate")
TARGET = "en"
BATCH = 25
RECENT_SECONDS = 2 * 86400
MAX_BODY_CHARS = 12000
DEFAULT_DAILY = {"deepl": 15000, "libretranslate": 200000, "mymemory": 4500}


class TranslateError(Exception):
    pass


def foreign(lang):
    return bool(lang) and lang not in (TARGET, "und")


# ---------------------------------------------------------------- services

def service():
    if os.environ.get("DEEPL_API_KEY"):
        return "deepl"
    if os.environ.get("LIBRETRANSLATE_URL"):
        return "libretranslate"
    return "mymemory"


def service_name():
    return {"deepl": "DeepL", "libretranslate": "LibreTranslate", "mymemory": "MyMemory"}[service()]


_session = None


def _http():
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers["User-Agent"] = config.user_agent()
    return _session


def _deepl(texts, source):
    key = os.environ["DEEPL_API_KEY"]
    host = "api-free.deepl.com" if key.endswith(":fx") else "api.deepl.com"
    r = _http().post(f"https://{host}/v2/translate", timeout=20,
                     headers={"Authorization": f"DeepL-Auth-Key {key}"},
                     data=[("text", t) for t in texts] + [("target_lang", "EN-US")]
                     + ([("source_lang", source.upper())] if source else []))
    if r.status_code == 456:
        raise TranslateError("DeepL monthly limit reached")
    if r.status_code != 200:
        raise TranslateError(f"DeepL HTTP {r.status_code}")
    return [t["text"] for t in r.json()["translations"]]


def _libre(texts, source):
    url = os.environ["LIBRETRANSLATE_URL"].rstrip("/") + "/translate"
    body = {"q": texts, "source": source or "auto", "target": TARGET, "format": "text"}
    if os.environ.get("LIBRETRANSLATE_API_KEY"):
        body["api_key"] = os.environ["LIBRETRANSLATE_API_KEY"]
    r = _http().post(url, json=body, timeout=30)
    if r.status_code != 200:
        raise TranslateError(f"LibreTranslate HTTP {r.status_code}")
    out = r.json()["translatedText"]
    return out if isinstance(out, list) else [out]


def _mymemory(texts, source):
    out = []
    for t in texts:
        # One text a request, at most 500 bytes each: longer text goes in pieces.
        pieces, cur = [], ""
        for sentence in t.replace("\n", " ").split(". "):
            add = (". " if cur else "") + sentence
            if len((cur + add).encode()) > 480 and cur:
                pieces.append(cur)
                cur = sentence
            else:
                cur += add
        pieces.append(cur)
        done = []
        for p in pieces:
            if not p.strip():
                continue
            r = _http().get("https://api.mymemory.translated.net/get", timeout=20,
                            params={"q": p, "langpair": f"{source or 'fr'}|{TARGET}"})
            data = r.json() if r.status_code == 200 else {}
            if data.get("responseStatus") not in (200, "200"):
                raise TranslateError(f"MyMemory: {data.get('responseDetails') or r.status_code}"[:200])
            text = data["responseData"]["translatedText"]
            if "MYMEMORY WARNING" in text:
                raise TranslateError("MyMemory daily limit reached")
            done.append(text)
        out.append(" ".join(done))
    return out


def translate_texts(texts, source):
    """English for each text (same order). Raises TranslateError."""
    if not texts:
        return []
    fn = {"deepl": _deepl, "libretranslate": _libre, "mymemory": _mymemory}[service()]
    try:
        out = fn(texts, (source or "").split("-")[0])
    except (requests.RequestException, ValueError, KeyError) as e:
        raise TranslateError(f"{service_name()}: {e}") from e
    if len(out) != len(texts):
        raise TranslateError("service returned the wrong number of texts")
    return out


# ---------------------------------------------------------------- daily budget

def daily_budget():
    try:
        return int(os.environ.get("TRANSLATE_DAILY_CHARS", DEFAULT_DAILY[service()]))
    except ValueError:
        return DEFAULT_DAILY[service()]


def _used_today(conn):
    day = time.strftime("%Y-%m-%d", time.gmtime())
    v = db.get_meta(conn, "translate_chars", "")
    return day, (int(v.split(" ")[1]) if v.startswith(day + " ") else 0)


def remaining(conn):
    return max(0, daily_budget() - _used_today(conn)[1])


def _spend(conn, n):
    day, used = _used_today(conn)
    db.set_meta(conn, "translate_chars", f"{day} {used + n}")


def _stop_for_today(conn):
    day, _ = _used_today(conn)
    db.set_meta(conn, "translate_chars", f"{day} {daily_budget()}")


# ---------------------------------------------------------------- storage

def get(conn, ids, target=TARGET):
    """{item id: row} of stored translations."""
    out, ids = {}, list(ids)
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        for r in conn.execute("SELECT * FROM translations WHERE target = ? AND item_id IN (%s)"  # nosec B608
                              % ",".join("?" * len(chunk)), (target, *chunk)):
            out[r["item_id"]] = r
    return out


def as_dict(r):
    return {"title": r["title"], "summary": r["summary"],
            "blocks": json.loads(r["body_json"]) if r["body_json"] else None}


def _save(conn, item_id, title, summary, blocks=None, target=TARGET):
    """Store a translation; blocks=None keeps any article text already stored."""
    body = json.dumps(blocks, ensure_ascii=False) if blocks is not None else None
    title, summary = title[:500], summary[:1000]
    if conn.execute("SELECT 1 FROM translations WHERE item_id = ? AND target = ?", (item_id, target)).fetchone():
        if body is None:
            conn.execute("UPDATE translations SET title = ?, summary = ? WHERE item_id = ? AND target = ?",
                         (title, summary, item_id, target))
        else:
            conn.execute("UPDATE translations SET title = ?, summary = ?, body_json = ?"
                         " WHERE item_id = ? AND target = ?", (title, summary, body, item_id, target))
    else:
        conn.execute("INSERT INTO translations (item_id, target, title, summary, body_json, created_at)"
                     " VALUES (?,?,?,?,?,?)", (item_id, target, title, summary, body or "", db.now()))


def apply(conn, rows, target=TARGET):
    """List rows as dicts, with English titles where a translation exists
    (orig_title keeps the original, translated_from its language)."""
    rows = [dict(r) for r in rows]
    found = get(conn, [r["id"] for r in rows if foreign(r.get("lang"))], target)
    for r in rows:
        t = found.get(r["id"])
        if t and t["title"]:
            r["orig_title"], r["translated_from"] = r["title"], r["lang"]
            r["title"] = t["title"]
            if t["summary"]:
                r["summary"] = t["summary"]
    return rows


# ---------------------------------------------------------------- jobs

def fill_recent(conn, deadline, limit=200):
    """Scheduled: translate the titles of recent foreign headlines from
    followed-area sources, within the day's budget. Returns how many."""
    since = int(time.time()) - RECENT_SECONDS
    rows = conn.execute(
        "SELECT i.id, i.title, i.lang FROM items i"
        " WHERE i.fetched_at > ? AND i.lang NOT IN ('en', 'und', '') AND i.category <> 'satire'"
        " AND i.feed_id IN (SELECT id FROM feeds WHERE areas <> '')"
        " AND NOT EXISTS (SELECT 1 FROM translations t WHERE t.item_id = i.id AND t.target = ?)"
        " ORDER BY i.fetched_at DESC LIMIT ?", (since, TARGET, limit)).fetchall()
    done = 0
    for k in range(0, len(rows), BATCH):
        batch = [r for r in rows[k:k + BATCH] if r["title"]]
        cost = sum(len(r["title"]) for r in batch)
        if time.time() > deadline or cost > remaining(conn):
            break
        by_lang = {}
        for r in batch:
            by_lang.setdefault(r["lang"], []).append(r)
        try:
            for lang, group in by_lang.items():
                for r, t in zip(group, translate_texts([r["title"] for r in group], lang)):
                    _save(conn, r["id"], t.strip() or r["title"], "")
                    done += 1
        except TranslateError as e:
            log.warning("translation stopped: %s", e)
            if "limit" in str(e):
                _stop_for_today(conn)
            conn.commit()
            break
        _spend(conn, cost)
        conn.commit()
    return done


def translate_item(conn, item, blocks):
    """On request: title, summary and as much of the article text as the
    day's budget allows. Returns (translation dict or None, reason)."""
    have = get(conn, [item["id"]]).get(item["id"])
    if have and (have["body_json"] or not blocks) and (have["summary"] or not item["summary"]):
        return as_dict(have), "stored"
    head = [item["title"] or "", item["summary"] or ""]
    room = remaining(conn) - sum(len(t) for t in head)
    if room < 0:
        return None, "limit"
    texts, cut = [], False
    for b in blocks or []:
        if b.get("t") == "img":
            continue
        x = b.get("x", "")
        if len(x) > room or sum(len(t) for t in texts) + len(x) > MAX_BODY_CHARS:
            cut = True
            break
        texts.append(x)
        room -= len(x)
    try:
        out = translate_texts(head + texts, item["lang"])
    except TranslateError as e:
        log.warning("translation of %s failed: %s", item["id"], e)
        if "limit" in str(e):
            _stop_for_today(conn)
            conn.commit()
            return None, "limit"
        return None, "failed"
    _spend(conn, sum(len(t) for t in head + texts))
    it, out_blocks = iter(out[2:]), []
    for b in blocks or []:
        if b.get("t") == "img":
            out_blocks.append(b)
            continue
        x = next(it, None)
        if x is None:
            break               # beyond the budget: left out rather than shown untranslated
        out_blocks.append(dict(b, x=x))
    _save(conn, item["id"], out[0].strip() or item["title"], out[1].strip(), out_blocks)
    conn.commit()
    return as_dict(get(conn, [item["id"]])[item["id"]]), "partial" if cut else "new"


def google_link(url):
    from urllib.parse import quote
    return f"https://translate.google.com/translate?sl=auto&tl={TARGET}&u={quote(url, safe='')}"
