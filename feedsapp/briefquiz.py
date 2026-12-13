"""A quiz for each daily briefing (/quiz/briefing/<date>).

One question per briefing story, never about deaths, attacks or disasters.
With the Claude API set up, questions are written by the quiz writer from
the story's stored headlines and summaries. Without it (no key, or no
credit), fill-in-the-blank questions are made from the headlines
themselves: a name or number that two outlets agree on is blanked out, and
the wrong options are names or numbers from the briefing's other stories.
"""
import logging
import random
import re

from . import briefing, db, quiz
from .dedupe import site_of

log = logging.getLogger(__name__)

KIND = "briefing"
TARGET = 10
BLANK = "_____"
MIN_WORDS = 5          # words left around the blank, so the question says something
# Never asked about (on top of briefing.TRAGEDY): facts still uncertain.
AVOID = re.compile(r"\b(war|attack(s|ed)?|injur(ed|y|ies)|wounded|missing|crash(es|ed)?|"
                   r"blast(s)?|explosion(s)?|fire(s)?|flood(s|ing)?|strike(s)? on)\b", re.I)


def _made_key(qid):
    return f"quiz_made:{qid}"


def made_by(conn, qid):
    return db.get_meta(conn, _made_key(qid), "") or "ai"


def _story_rows(conn, story):
    rows = briefing.source_rows(conn, {"sections": [{"stories": [story]}]})
    out = []
    for i in story["sources"]:
        r = rows.get(i)
        if r is None:
            continue
        summ = conn.execute("SELECT summary FROM items WHERE id = ?", (i,)).fetchone()[0] or ""
        out.append({"id": i, "title": r["title"], "link": r["link"], "summary": summ,
                    "source": r["feed_title"] or r["source_name"] or site_of(r["link"])})
    return out


def stories(conn, content):
    """[(story, rows)] that may be asked about, in briefing order."""
    out = []
    for sec in content["sections"]:
        for st in sec["stories"][:sec.get("limit", 99)]:
            rows = _story_rows(conn, st)
            text = " ".join([st["title"], *st["paragraphs"], *[r["title"] for r in rows]])
            if briefing.TRAGEDY.search(text) or AVOID.search(text) or quiz.SENSITIVE.search(st["title"]):
                continue
            out.append((st, rows))
    return out


def _sources(rows):
    return [{"title": r["title"], "link": r["link"], "source": r["source"]} for r in rows[:4]]


# ---------------------------------------------------------------- written by the AI

def candidates(conn, content):
    out = []
    for st, rows in stories(conn, content):
        if not rows:
            continue
        lines = ["Sources about one story:"]
        for n, r in enumerate(rows[:6], 1):
            lines.append(f"{n}. Headline: {r['title']}\n   Source: {r['source']}\n"
                         f"   Summary: {r['summary'] or '(none)'}")
        out.append((st.get("key") or f"t{rows[0]['id']}", "\n".join(lines), _sources(rows)))
    return out


# ---------------------------------------------------------------- fill in the blank

NAME = re.compile(r"(?<![\w'’])((?:[A-Z][\w'’-]*[a-z][\w'’-]*|[A-Z]{2,5})"
                  r"(?:[ \t]+(?:[A-Z][\w'’-]*[a-z][\w'’-]*|[A-Z]{2,5}|de|da|van|von|al)){0,3})")
SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|\s+[–—-]\s+|:\s+")
MONEY = re.compile(r"[$£€]\d[\d,.]*(?:\s?(?:million|billion|bn|m))?", re.I)
NOT_NAMES = set("""The A An In On At For To Of And But Or As By With From How Why What Who When Where
Which After Before Over Under More Most First Last This That These Those It Its He She They
We You I Is Are Was Were Will Would Can Could May Might Not No Yes Today Watch Live Breaking Video
Exclusive Update Report Reports Says Said Here There Inside About Just Also Now Then Than Why's
EPL BREAKING US UK EU UN One Two Three Four Five Six Seven Eight Nine Ten Let Listen Learn Read
See Find Get Meet Follow Click Sign Subscribe Share Prize World's Week Weekend Season Episode Part Chapter""".split())
MONTHS = set("January February March April May June July August September October November December "
             "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split())


def _clean_title(t):
    t = re.sub(r"\s+[|–—-]\s+[^|–—-]{2,40}$", "", t.strip())      # " | The Guardian" endings
    return re.sub(r"^\s*(EPL|LIVE|WATCH|BREAKING|VIDEO|EXCLUSIVE)\s*[:|-]\s*", "", t, flags=re.I)


def _names(text):
    """Proper-name phrases in a headline (not its first word unless repeated)."""
    out = []
    for m in NAME.finditer(text):
        words = m.group(1).split()
        while words and (words[0] in NOT_NAMES or words[0] in MONTHS):
            words = words[1:]
        while words and (words[-1] in NOT_NAMES or words[-1] in MONTHS):
            words = words[:-1]
        if not words:
            continue
        # "Man City's" -> "Man City"; "Netflix's The Perfect Couple" -> "Netflix"
        for k, w in enumerate(words):
            if re.search(r"['’]s$", w):
                words = words[:k] + [re.sub(r"['’]s$", "", w)]
                break
        phrase = " ".join(words).rstrip(".’'")
        if len(phrase) < 3:
            continue
        out.append((phrase, m.start() == 0 or text[:m.start()].strip() == ""))
    return out


def _sentence_case(text):
    """True for ordinary sentences ("Joshua beat Fury in Cardiff"), false for
    Title Case Headlines, where every word looks like a name."""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'’]+", text) if len(w) > 3]
    if len(words) < 4:
        return False
    return sum(1 for w in words if w[0].isupper()) / len(words) < 0.8


ADJECTIVE = re.compile(r"^[A-Z][a-z]+(ian|ean|ese|ish|ic|i)$")    # Russian, Chinese, British, Israeli


def known_names(texts):
    """Names as they appear mid-sentence in sentence-case text."""
    out = set()
    for t in texts:
        if not _sentence_case(t):
            continue
        for phrase, at_start in (x for part in SENTENCE_END.split(t) for x in _names(part)):
            if at_start or (" " not in phrase and ADJECTIVE.match(phrase)):
                continue
            out.add(phrase)
    return out


def _confirmed(phrase, rows):
    """How many outlets mention the phrase."""
    p = phrase.lower()
    return len({site_of(r["link"]) for r in rows if p in (r["title"] + " " + r["summary"]).lower()})


def _money_options(answer, rnd):
    m = re.match(r"([$£€])([\d,.]+)(.*)", answer)
    if not m:
        return None
    sym, num, rest = m.groups()
    try:
        n = float(num.replace(",", ""))
    except ValueError:
        return None
    outs = []
    for f in (0.5, 2, 5, 0.25, 3, 10):
        v = n * f
        s = f"{sym}{v:,.0f}{rest}" if v >= 1 else f"{sym}{v:g}{rest}"
        if s != answer and s not in outs:
            outs.append(s)
    rnd.shuffle(outs)
    return outs[:3]


def _texts(st, rows):
    return [_clean_title(st["title"]), *st.get("paragraphs", []),
            *[_clean_title(r["title"]) for r in rows], *[r["summary"] for r in rows]]


def cloze_question(st, rows, near, far, rnd):
    """One fill-in-the-blank question for a story, or None. `near` and `far`
    are names from the same section and from the rest of the briefing."""
    texts = _texts(st, rows)
    story_text = " ".join(texts).lower()
    names = known_names(texts)
    for text in [_clean_title(st["title"])] + [_clean_title(r["title"]) for r in rows]:
        if len(text) > 160:
            continue
        # A sum of money two outlets agree on.
        for m in MONEY.finditer(text):
            ans = m.group(0).strip()
            opts = _money_options(ans, rnd)
            if opts and _confirmed(ans, rows) >= 2 and len(text.replace(ans, " ").split()) >= MIN_WORDS:
                return text.replace(ans, BLANK, 1), ans, opts
        # A name two outlets agree on, written as a name in ordinary text.
        for phrase, at_start in _names(text):
            if phrase not in names or _confirmed(phrase, rows) < 2 or text.count(phrase) > 1:
                continue
            if len(text.replace(phrase, " ").split()) < MIN_WORDS:
                continue
            n = len(phrase.split())
            wrong = []
            for pool, spread in ((near, 0), (far, 0), (near, 1), (far, 1)):
                cands = [p for p in pool if abs(len(p.split()) - n) <= spread
                         and p.lower() not in story_text and p not in wrong]
                rnd.shuffle(cands)
                wrong += cands[:3 - len(wrong)]
                if len(wrong) == 3:
                    return text.replace(phrase, BLANK, 1), phrase, wrong
    return None


def cloze_questions(conn, content, day):
    rnd = random.Random(f"briefing-{day}")
    chosen = stories(conn, content)
    # Wrong options are real names from the briefing's other quizzable
    # stories, from the same section first.
    by_section, section_of = {}, {}
    for sec in content["sections"]:
        for st in sec["stories"][:sec.get("limit", 99)]:
            section_of[id(st)] = sec["heading"]
    for st, rows in chosen:
        by_section.setdefault(section_of.get(id(st)), set()).update(known_names(_texts(st, rows)))
    out = []
    for st, rows in chosen:
        sec = section_of.get(id(st))
        near = sorted(by_section.get(sec, set()))
        far = sorted(set().union(*by_section.values()) - set(near)) if by_section else []
        got = cloze_question(st, rows, near, far, rnd)
        if not got:
            continue
        text, answer, wrong = got
        lead = next((r for r in rows if answer.lower() in r["title"].lower()), rows[0] if rows else None)
        expl = (f"{lead['source']} reported: “{lead['title']}”" if lead else f"From the briefing: {st['title']}")
        q = quiz.shuffle_options({"question": f"Fill in the blank: {text}", "options": [answer] + wrong,
                                  "answer_index": 0, "explanation": expl}, f"{day}-{len(out)}")
        q["sources"] = _sources(rows)
        out.append(q)
        if len(out) >= TARGET:
            break
    return out


# ---------------------------------------------------------------- making it

def make(conn, day, ask=None, deadline=None, use_ai=True):
    """Make (or carry on) the quiz for the day's briefing. Returns a status.
    With use_ai it waits until the briefing itself is written, unless the
    AI can't be used today (no credit, bad key): then, and without AI, it
    makes fill-in-the-blank questions at once."""
    got = briefing.load(conn, day)
    if not got:
        return "no briefing"
    _, content, b_made_by = got
    qid, status, _ = quiz.ensure_quiz(conn, KIND, "", day)
    if status == "ready":
        return "ready"
    if use_ai and ask is None and briefing.ai_blocked(conn):
        use_ai = False
    if use_ai and b_made_by == "auto":
        return "waiting for the briefing to be written"
    if use_ai:
        cands = candidates(conn, content)
        ask = ask or (lambda prompt: quiz.llm.ask_json(quiz.SYSTEM, prompt, quiz.QUESTION_SCHEMA,
                                                         effort="medium"))
        status = quiz.write_questions(conn, qid, cands, ask, deadline,
                                      seed=day, target=min(TARGET, max(1, len(cands))), can_fail=False)
        if status == "ready":
            db.set_meta(conn, _made_key(qid), "ai")
            return "ready (AI)"
        p = quiz.progress(conn, qid)
        if not briefing._fatal(p.get("last_error", "")):
            return f"working: {quiz._count(conn, qid)} questions"
        briefing.block_ai(conn)
    # No AI (or it can't be used today): fill in the blank from the headlines.
    conn.execute("DELETE FROM questions WHERE quiz_id = ?", (qid,))
    qs = cloze_questions(conn, content, day)
    if not qs:
        conn.execute("UPDATE quizzes SET status = 'failed' WHERE id = ?", (qid,))
        conn.commit()
        return "failed: no questions could be made"
    quiz._store_questions(conn, qid, qs)
    db.set_meta(conn, _made_key(qid), "cloze")
    conn.execute("UPDATE quizzes SET status = 'ready' WHERE id = ?", (qid,))
    conn.commit()
    return f"ready (fill in the blank, {len(qs)} questions)"


def load(conn, day):
    q, questions = quiz.load(conn, day, kind=KIND)
    return q, questions, (made_by(conn, q["id"]) if q else None)


def summary(conn, day):
    q = conn.execute("SELECT id, status FROM quizzes WHERE kind = ? AND quiz_date = ?",
                     (KIND, day)).fetchone()
    if not q:
        return None
    n = conn.execute("SELECT COUNT(*) FROM questions WHERE quiz_id = ?", (q["id"],)).fetchone()[0]
    return {"status": q["status"], "questions": n}

