"""Daily current-events quiz built only from stored headlines and summaries."""
import json
import logging
import random
import re
from datetime import date

from . import browse, config, db, hdate, llm
from .dedupe import site_of
from .items import SOURCES

log = logging.getLogger(__name__)

QUESTIONS = 10
CANDIDATES = 20          # clusters offered to the LLM; some get skipped
MIN_SHARED = 3           # shared significant words for two headlines to be one story
MIN_JACCARD = 0.3

STOPWORDS = set("""
a an the and or but if of to in on at by for with from as is are was were be been being
it its this that these those than then there their they them he she his her we our you
your i me my not no yes do does did done has have had will would can could should may
might must says said say new after before over under into out up down about more most
amid against off just how why what who when where which while also via per vs year years
day days week weeks today first last one two three four five six seven eight nine ten
""".split())

# Headlines about these are left out: facts in ongoing tragedies are often uncertain.
SENSITIVE = re.compile(
    r"\b(kill(s|ed|ing)?|dead|death(s)?|die(s|d)?|dying|shoot(ing|er|s)?|shot|"
    r"massacre|murder(s|ed)?|terror(ist|ism)?|bomb(ing|s|ed)?|attack(s|ed)?|"
    r"crash(es|ed)?|wreck|victim(s)?|injur(ed|ies|y)|wound(ed)?|missing|"
    r"hostage(s)?|earthquake|tsunami|hurricane|wildfire|flood(s|ing)?|"
    r"famine|genocide|war|airstrike(s)?|suicide|abuse(d)?|rape(d)?|stab(bed|bing)?)\b",
    re.I)
OPINION = re.compile(r"^\s*(opinion|op-ed|editorial|column|analysis|commentary|letters?)\b|"
                     r"\b(opinion|op-ed)\s*[:|]", re.I)


def tokens(text):
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


def candidate_items(conn, now, hours):
    cats = config.quiz_categories()
    if not cats:
        return []
    marks = ",".join("?" * len(cats))
    # Only feeds whose category came from a source list or a human: a guessed
    # category could hide a satire or opinion feed.
    rows = conn.execute(
        f"SELECT i.*, f.title AS feed_title FROM items i JOIN feeds f ON f.id = i.feed_id"  # values are ? parameters  # nosec B608
        f" WHERE i.source = 'feed' AND i.category IN ({marks})"
        f" AND i.category NOT IN ('satire','opinion') AND f.category NOT IN ('satire','opinion')"
        f" AND f.needs_review = 0 AND i.published_at >= ? ORDER BY i.published_at DESC",
        (*cats, now - hours * 3600)).fetchall()
    out = []
    for r in rows:
        if SENSITIVE.search(r["title"]) or SENSITIVE.search(r["summary"]):
            continue
        if OPINION.search(r["title"]):
            continue
        out.append(r)
    return out


def cluster(items):
    """Group headlines about the same story. Returns list of lists of rows,
    sorted by number of independent sites (desc), then recency."""
    toks = [tokens(r["title"]) for r in items]
    parent = list(range(len(items)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = toks[i], toks[j]
            shared = len(a & b)
            if shared >= MIN_SHARED and shared / len(a | b) >= MIN_JACCARD:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(items)):
        groups.setdefault(find(i), []).append(items[i])
    clusters = list(groups.values())
    clusters.sort(key=lambda c: (-len({site_of(r["link"]) for r in c}),
                                 -max(r["published_at"] for r in c)))
    return clusters


def independent_sources(c):
    return len({site_of(r["link"]) for r in c})


def pick_stories(conn, now=None, n=CANDIDATES):
    """Clusters to try, multi-source stories first. Looks at the last 24 hours
    and widens to 48 if there are not enough confirmed stories."""
    now = now or db.now()
    clusters = cluster(candidate_items(conn, now, 24))
    if sum(1 for c in clusters if independent_sources(c) >= 2) < QUESTIONS:
        clusters = cluster(candidate_items(conn, now, 48))
    return clusters[:n]


QUESTION_SCHEMA = {
    "type": "object",
    "properties": {
        "skip": {"type": "boolean"},
        "question": {"type": "string"},
        "options": {"type": "array", "items": {"type": "string"}},
        "answer_index": {"type": "integer"},
        "explanation": {"type": "string"},
    },
    "required": ["skip", "question", "options", "answer_index", "explanation"],
    "additionalProperties": False,
}

SYSTEM = """You write one multiple-choice question for a neutral daily news quiz.

Rules:
- Use ONLY facts stated in the headlines and summaries given. Do not add any
  outside knowledge, dates, numbers or names that are not in the text.
- If the sources disagree on a fact, do not ask about that fact.
- Exactly 4 options, exactly 1 correct. Wrong options must be plausible but
  clearly wrong according to the text. Options are short (under 12 words).
- Ask about a plain fact (who, what, where, how many). No opinion questions,
  no trick or "gotcha" questions, no questions that take a side on politics.
- The explanation is one neutral sentence saying what the sources report.
- Write the question, options and explanation in English, whatever the
  language of the sources.
- Set skip to true (and leave the other fields empty) if the story is an
  ongoing tragedy, disaster or violent event, if its facts look uncertain,
  if it is opinion or satire, or if the text has no clear checkable fact."""


def build_prompt(stories):
    lines = ["Sources about one story:"]
    for i, r in enumerate(stories, 1):
        lines.append(f"{i}. Headline: {r['title']}\n   Source: {r['feed_title']}\n   Summary: {r['summary'] or '(none)'}")
    return "\n".join(lines)


def validate(q):
    """Return a cleaned question dict or None."""
    if not isinstance(q, dict) or q.get("skip"):
        return None
    opts = [str(o).strip() for o in q.get("options") or []]
    if len(opts) != 4 or any(not o for o in opts) or len({o.lower() for o in opts}) != 4:
        return None
    ans = q.get("answer_index")
    if not isinstance(ans, int) or not 0 <= ans <= 3:
        return None
    question = str(q.get("question", "")).strip()
    expl = str(q.get("explanation", "")).strip()
    if not question or not expl:
        return None
    return {"question": question, "options": opts, "answer_index": ans, "explanation": expl}


def shuffle_options(q, seed):
    """Shuffle so the right answer isn't always in the same slot."""
    order = list(range(4))
    random.Random(seed).shuffle(order)
    return {**q, "options": [q["options"][i] for i in order],
            "answer_index": order.index(q["answer_index"])}


def daily_candidates(conn, now=None):
    """[(key, prompt, sources)] for the daily quiz: one per story, multi-source
    stories first, up to 4 sources per story (one per site)."""
    out = []
    for c in pick_stories(conn, now):
        seen, stories = set(), []
        for r in sorted(c, key=lambda r: -r["published_at"]):
            s = site_of(r["link"])
            if s not in seen:
                seen.add(s)
                stories.append(r)
        stories = stories[:4]
        key = "s" + str(min(r["id"] for r in c))
        out.append((key, build_prompt(stories),
                    [{"title": r["title"], "link": r["link"], "source": r["feed_title"]} for r in stories]))
    return out


def generate(conn, quiz_date=None, now=None, ask=None, deadline=None):
    """Write the daily quiz for quiz_date (default today), or carry on writing
    it. With a deadline (unix time) it stops in time and the next call picks up
    where it left off. Returns the quiz id once it is ready, else None.
    `ask` lets tests replace the LLM call."""
    quiz_date = quiz_date or date.today().isoformat()
    qid, status, _ = ensure_quiz(conn, "daily", "", quiz_date)
    if status == "ready":
        return qid
    ask = ask or (lambda prompt: llm.ask_json(SYSTEM, prompt, QUESTION_SCHEMA, effort="medium"))
    # Never 'failed': early in the day there may be too few stories, and
    # each later run brings new headlines to try.
    status = write_questions(conn, qid, daily_candidates(conn, now), ask, deadline, seed=quiz_date,
                             can_fail=False)
    return qid if status == "ready" else None


# ---------------------------------------------------------------- writing questions

WORKERS = 5             # questions written at once
CALL_SECONDS = 75       # time to allow for one call when watching a deadline
MIN_READY = 3           # fewest questions worth publishing once stories run out
LOCK_SECONDS = 6 * 60   # a run that holds a quiz this long has died


def progress(conn, qid):
    """What has happened while writing a quiz: tried candidate keys and
    counts of skipped/invalid/failed calls, with the last error."""
    raw = db.get_meta(conn, f"quiz_progress:{qid}", "")
    p = json.loads(raw) if raw else {}
    p.setdefault("tried", [])
    for k in ("skipped", "errors", "made"):
        p.setdefault(k, 0)
    p.setdefault("last_error", "")
    return p


def _save_progress(conn, qid, p):
    db.set_meta(conn, f"quiz_progress:{qid}", json.dumps(p))


def _count(conn, qid):
    return conn.execute("SELECT COUNT(*) FROM questions WHERE quiz_id = ?", (qid,)).fetchone()[0]


def write_questions(conn, qid, candidates, ask, deadline=None, seed="", target=QUESTIONS,
                    can_fail=True):
    """Write questions for quiz `qid` from `candidates` [(key, prompt, sources)],
    several at a time, saving each one as soon as it is written. Candidates
    already tried for this quiz are not tried again, so a run that stops (a
    deadline, a crash, a host time limit) loses nothing. Returns the quiz's
    status: 'ready' (enough questions, or the candidates ran out with at least
    MIN_READY), 'failed' (ran out with fewer), or 'working' (more to do)."""
    import time
    from concurrent.futures import ThreadPoolExecutor, as_completed
    now = time.time()
    lock = db.get_meta(conn, f"quiz_lock:{qid}", "")
    if lock and now - float(lock) < LOCK_SECONDS:
        return "working"                         # another run is writing it
    db.set_meta(conn, f"quiz_lock:{qid}", str(now))
    conn.execute("UPDATE quizzes SET status = 'working' WHERE id = ? AND status <> 'ready'", (qid,))
    conn.commit()
    p = progress(conn, qid)
    tried = set(p["tried"])
    todo = [c for c in candidates if c[0] not in tried]
    have = _count(conn, qid)

    def time_left():
        return deadline is None or time.time() < deadline - CALL_SECONDS

    def one(cand):
        try:
            return cand, validate(ask(cand[1])), None
        except Exception as e:                   # an API error must not stop the others
            return cand, None, e

    try:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            running = set()
            it = iter(todo)
            while True:
                while len(running) < WORKERS and have + len(running) < target and time_left():
                    cand = next(it, None)
                    if cand is None:
                        break
                    running.add(pool.submit(one, cand))
                if not running:
                    break
                done = next(as_completed(running))
                running.discard(done)
                cand, q, err = done.result()
                p["tried"].append(cand[0])
                if err is not None:
                    p["errors"] += 1
                    p["last_error"] = f"{type(err).__name__}: {err}"[:300]
                    log.warning("quiz %s: question failed: %s", qid, p["last_error"])
                elif q is None:
                    p["skipped"] += 1
                elif have < target:
                    q = shuffle_options(q, f"{seed}-{qid}-{have}")
                    q["sources"] = cand[2]
                    _store_questions(conn, qid, [q], start=have)
                    have += 1
                    p["made"] += 1
                _save_progress(conn, qid, p)
                conn.commit()
        exhausted = all(c[0] in set(p["tried"]) for c in candidates)
        if have >= target or (exhausted and have >= MIN_READY):
            status = "ready"
        elif exhausted and can_fail:
            status = "failed"
            if not p["last_error"] and not candidates:
                p["last_error"] = "no suitable stories or items to ask about"
        else:
            status = "working"
        conn.execute("UPDATE quizzes SET status = ? WHERE id = ?", (status, qid))
        _save_progress(conn, qid, p)
        log.info("quiz %s: %s, %d questions (%d skipped, %d errors)", qid, status, have,
                 p["skipped"], p["errors"])
        return status
    finally:
        db.set_meta(conn, f"quiz_lock:{qid}", "")
        conn.commit()


def _store_questions(conn, qid, made, start=0):
    for pos, q in enumerate(made, start):
        conn.execute(
            "INSERT INTO questions (quiz_id, position, question, options_json, answer_index,"
            " explanation, sources_json) VALUES (?,?,?,?,?,?,?)",
            (qid, pos, q["question"], json.dumps(q["options"]), q["answer_index"],
             q["explanation"], json.dumps(q["sources"])))
    conn.commit()


def load(conn, quiz_date, kind="daily", params=""):
    quiz = conn.execute("SELECT * FROM quizzes WHERE kind = ? AND params = ? AND quiz_date = ?",
                        (kind, params, quiz_date)).fetchone()
    return load_quiz(conn, quiz)


def load_by_id(conn, qid):
    return load_quiz(conn, conn.execute("SELECT * FROM quizzes WHERE id = ?", (qid,)).fetchone())


def load_quiz(conn, quiz):
    if not quiz:
        return None, []
    qs = []
    for r in conn.execute("SELECT * FROM questions WHERE quiz_id = ? ORDER BY position", (quiz["id"],)):
        qs.append({"id": r["id"], "question": r["question"], "options": json.loads(r["options_json"]),
                   "answer_index": r["answer_index"], "explanation": r["explanation"],
                   "sources": json.loads(r["sources_json"])})
    return quiz, qs


# ---------------------------------------------------------------- history quizzes

HISTORY_SYSTEM = """You write one multiple-choice question for a neutral history quiz.

Rules:
- Use ONLY the facts in the item given: its text, its date as shown, and its
  summary. Do not add outside knowledge, names, numbers or dates.
- Give the date only as precisely as it is shown (a century stays a century).
- Exactly 4 options, exactly 1 correct. Wrong options must be plausible but
  clearly wrong according to the text. Options are short (under 12 words).
- Ask about a plain fact (who, what, where, when). No opinion questions, no
  trick or "gotcha" questions, no questions that take a side on politics.
- The explanation is one neutral sentence saying what the source states.
- Write the question, options and explanation in English, whatever the
  language of the item.
- Set skip to true (and leave the other fields empty) if the item is satire or
  opinion, if it is about an ongoing tragedy, if its facts look uncertain or
  garbled (e.g. bad OCR), or if it has no clear checkable fact."""

RECENT_YEARS = 5   # recent items get the tragedy filter, as in the daily quiz


def history_candidates(conn, where, params, seed, n=CANDIDATES * 3):
    now_year = hdate.current_year()
    rows = conn.execute(
        "SELECT i.*, f.title AS feed_title FROM items i LEFT JOIN feeds f ON f.id = i.feed_id"  # values are ? parameters  # nosec B608
        f" WHERE ({where}) AND i.category NOT IN ('satire','opinion')"
        " AND (i.feed_id IS NULL OR (f.needs_review = 0 AND f.category NOT IN ('satire','opinion')))"
        " AND NOT (i.source = 'gdelt' AND i.kind = 'event')"
        " ORDER BY ((i.id * ?) % 4294967291), i.id LIMIT ?",
        (*params, browse.random_multiplier(seed), n)).fetchall()
    out = []
    for r in rows:
        if len(r["title"]) < 15 or OPINION.search(r["title"]):
            continue
        if r["year"] >= now_year - RECENT_YEARS and (SENSITIVE.search(r["title"]) or SENSITIVE.search(r["summary"])):
            continue
        out.append(r)
    return out


def source_label(r):
    name = r["source_name"] or r["feed_title"] or ""
    via = SOURCES.get(r["source"], r["source"])
    return f"{name} (via {via})" if name and name.lower() != via else via


def build_history_prompt(r):
    lines = [f"Item: {r['title']}", f"Date: {hdate.format_row(r)}"]
    if r["date_text"]:
        lines.append(f"Date note: {r['date_text']}")
    if r["summary"]:
        lines.append(f"Summary: {r['summary']}")
    lines.append(f"Source: {source_label(r)}")
    return "\n".join(lines)


def ensure_quiz(conn, kind, params, quiz_date):
    """Get or create a quiz row. Returns (id, status, created)."""
    row = conn.execute("SELECT id, status FROM quizzes WHERE kind = ? AND params = ? AND quiz_date = ?",
                       (kind, params, quiz_date)).fetchone()
    if row:
        return row["id"], row["status"], False
    qid = conn.execute("INSERT OR IGNORE INTO quizzes (kind, params, quiz_date, status, created_at)"
                       " VALUES (?,?,?,'pending',?) RETURNING id",
                       (kind, params, quiz_date, db.now())).fetchone()
    conn.commit()
    if qid is None:        # created by someone else in the meantime
        return ensure_quiz(conn, kind, params, quiz_date)
    # A deleted quiz's id can be reused: start its notes afresh.
    db.set_meta(conn, f"quiz_progress:{qid[0]}", "")
    db.set_meta(conn, f"quiz_made:{qid[0]}", "")
    conn.commit()
    return qid[0], "pending", True


def fill_history_quiz(conn, qid, where, params, seed, ask=None, deadline=None):
    """Write (or carry on writing) a history quiz. Returns its status."""
    ask = ask or (lambda prompt: llm.ask_json(HISTORY_SYSTEM, prompt, QUESTION_SCHEMA, effort="medium"))
    cands = [("i" + str(r["id"]), build_history_prompt(r),
              [{"title": r["title"], "link": r["link"], "source": source_label(r)}])
             for r in history_candidates(conn, where, params, seed)]
    return write_questions(conn, qid, cands, ask, deadline, seed=seed)


def onthisday_where(month, day, this_year):
    return ("i.month = ? AND i.day = ? AND i.year < ? AND i.precision IN ('day','second')",
            [month, day, this_year])


def range_where(lo, hi):
    return "i.sort_key BETWEEN ? AND ?", [lo, hi]


def history_spec(kind, params, quiz_date):
    """(where, params, seed) for a pending history quiz, from its stored row;
    the same values the web page uses when it starts one."""
    if kind == "onthisday":
        d = date.fromisoformat(quiz_date)
        w, p = onthisday_where(d.month, d.day, d.year)
        return w, p, d.toordinal()
    lo, hi = map(int, params.split(".."))
    w, p = range_where(lo, hi)
    return w, p, lo % 2 ** 31 + hi % 997


def fill_pending(conn, deadline, ask=None):
    """Write requested history quizzes until the deadline. Used where no
    background thread survives the request (Vercel); a quiz not finished in
    one run is carried on in the next."""
    import time
    done = 0
    while time.time() < deadline - CALL_SECONDS:
        rows = conn.execute("SELECT id, kind, params, quiz_date FROM quizzes WHERE status IN ('pending', 'working')"
                            " AND kind IN ('onthisday', 'range') ORDER BY id").fetchall()
        row = next((r for r in rows if not _locked(conn, r["id"])), None)
        if not row:
            break
        try:
            w, p, seed = history_spec(row["kind"], row["params"], row["quiz_date"])
            fill_history_quiz(conn, row["id"], w, p, seed, ask, deadline)
        except Exception:
            log.exception("history quiz %s failed", row["id"])
            conn.rollback()
            conn.execute("UPDATE quizzes SET status = 'failed' WHERE id = ?", (row["id"],))
            conn.commit()
        done += 1
        if conn.execute("SELECT status FROM quizzes WHERE id = ?", (row["id"],)).fetchone()[0] == "working":
            break                                # out of time for this run
    return done


def _locked(conn, qid):
    import time
    lock = db.get_meta(conn, f"quiz_lock:{qid}", "")
    return bool(lock) and time.time() - float(lock) < LOCK_SECONDS


def generate_onthisday(conn, today=None, ask=None):
    today = today or date.today()
    qid, status, _ = ensure_quiz(conn, "onthisday", f"{today:%m-%d}", today.isoformat())
    if status == "ready":
        return qid
    w, p = onthisday_where(today.month, today.day, today.year)
    fill_history_quiz(conn, qid, w, p, seed=today.toordinal(), ask=ask)
    return qid
