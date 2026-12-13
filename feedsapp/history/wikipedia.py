"""Wikipedia: "Portal:Current events" pages and "<Year>" / "<Year> in <topic>"
pages. One item per listed event, linked to the Wikipedia article it names.

Pages are read as raw wikitext (index.php?action=raw), one request at a time,
with a descriptive User-Agent, as Wikimedia's API etiquette asks.
"""
import hashlib
import html
import re
from datetime import date
from urllib.parse import quote

from .. import hdate, items
from .jobs import Source, check_response

RAW = "https://en.wikipedia.org/w/index.php?title={}&action=raw"
WIKI = "https://en.wikipedia.org/wiki/"
MONTHS = hdate.MONTH_NAMES
_MONTH_RE = "|".join(m.capitalize() for m in MONTHS)

PORTAL_SECTIONS = {
    "armed conflicts and attacks": "news", "attacks and armed conflicts": "news",
    "arts and culture": "other", "business and economy": "business",
    "business and economics": "business", "disasters and accidents": "news",
    "health and environment": "science", "health and medicine": "science",
    "international relations": "news", "law and crime": "news",
    "politics and elections": "news", "science and technology": "science",
    "sports": "sports", "sport": "sports",
}
YEAR_SKIP_SECTIONS = {"births", "deaths", "references", "see also", "external links", "notes",
                      "further reading", "sources", "bibliography", "calendar", "holidays",
                      "nobel prizes", "fictional events", "footnotes", "citations", "awards"}


# ---------------------------------------------------------------- wikitext

def _strip_templates(s):
    s = re.sub(r"\{\{\s*(?:nowrap|lang\|[^|{}]*|small|nobr)\|([^{}]*)\}\}", r"\1", s, flags=re.I)
    s = re.sub(r"\{\{\s*convert\|([\d.,]+)\|([^|{}]+)[^{}]*\}\}", r"\1 \2", s, flags=re.I)
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    return s


def clean_wikitext(s):
    s = re.sub(r"<!--.*?-->", "", s, flags=re.S)
    s = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", s, flags=re.S | re.I)
    s = _strip_templates(s)
    s = re.sub(r"\[\[(?:File|Image|Category):[^\]]*\]\]", "", s, flags=re.I)
    s = re.sub(r"\[\[[^\]|]*\|([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\[\[([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\[https?://\S+\s+([^\]]*)\]", r"\1", s)
    s = re.sub(r"\[https?://\S+\]", "", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("'''", "").replace("''", "").replace("&nbsp;", " ")
    s = re.sub(r"\(\s*\)", "", s)
    return re.sub(r"\s+", " ", s).strip(" *:;")


def _is_date_link(target):
    t = target.strip()
    return bool(re.fullmatch(rf"(?:{_MONTH_RE})(?: \d{{1,2}})?|\d{{1,2}} (?:{_MONTH_RE})|\d{{1,4}}(?: BC)?", t))


def first_link(s):
    for m in re.finditer(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]", s):
        target = m.group(1).strip()
        if ":" in target.split(" ")[0] or _is_date_link(target):
            continue
        return target
    return None


def article_url(title):
    t = title.strip().replace(" ", "_")
    t = t[:1].upper() + t[1:]
    return WIKI + quote(t, safe="_(),'-.:/!")


def _bullets(lines):
    """[(depth, text)] -> [(depth, text, is_leaf, parents)]"""
    out, stack = [], []
    for i, (depth, text) in enumerate(lines):
        nxt = lines[i + 1][0] if i + 1 < len(lines) else 0
        stack = stack[:depth - 1]
        out.append((depth, text, nxt <= depth, list(stack)))
        stack.append(text)
    return out


def _heading(line):
    m = re.fullmatch(r"\s*(=+)\s*(.*?)\s*\1\s*", line)
    if m:
        return len(m.group(1)), m.group(2)
    m = re.fullmatch(r"\s*'''([^']+?)'''\s*:?\s*", line) or re.fullmatch(r"\s*;\s*(.+?)\s*", line)
    if m:
        return 9, m.group(1)
    return None


# ---------------------------------------------------------------- portal

def parse_portal_events(wikitext):
    """[(section, leaf_text_raw, parents_raw)] for every bullet leaf."""
    section, bullets, out = "", [], []

    def flush():
        for depth, text, leaf, parents in _bullets(bullets):
            if leaf:
                out.append((section, text, parents))
        bullets.clear()

    for line in wikitext.splitlines():
        h = _heading(line)
        if h:
            flush()
            section = clean_wikitext(h[1]).lower()
            continue
        m = re.match(r"^(\*+)\s*(.*)$", line)
        if m:
            bullets.append((len(m.group(1)), m.group(2)))
    flush()
    return out


def portal_items(wikitext, y, m, d, page_title):
    out = []
    for section, raw, parents in parse_portal_events(wikitext):
        text = clean_wikitext(raw)
        if len(text) < 15:
            continue
        target = first_link(raw) or next((first_link(p) for p in reversed(parents) if first_link(p)), None)
        topic = " › ".join(t for t in (clean_wikitext(p) for p in parents) if t)
        out.append({
            "title": text, "link": article_url(target) if target else article_url(page_title),
            "summary": topic, "category": PORTAL_SECTIONS.get(section, "news"),
            "year": y, "month": m, "day": d, "precision": "day",
            "uniq_key": f"wp:ce:{y:04d}-{m:02d}-{d:02d}:" + hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:16],
        })
    return out


def portal_day_title(d):
    return f"Portal:Current events/{d.year} {MONTHS[d.month - 1].capitalize()} {d.day}"


def portal_month_title(y, m):
    return f"Portal:Current events/{MONTHS[m - 1].capitalize()} {y}"


def split_month_page(wikitext, y, m):
    """A month page either transcludes day pages (-> list of their titles)
    or lists events under day headings (-> {day: wikitext})."""
    trans = re.findall(r"\{\{\s*:?\s*(Portal:Current events/\d{4} \w+ \d{1,2})\s*\}\}", wikitext)
    if trans:
        return trans, {}
    days, cur, buf = {}, None, []
    for line in wikitext.splitlines():
        h = _heading(line)
        if h:
            txt = clean_wikitext(h[1])
            mm = re.search(rf"(?:({_MONTH_RE})\s+(\d{{1,2}})|(\d{{1,2}})\s+({_MONTH_RE}))", txt)
            if mm:
                if cur:
                    days[cur] = "\n".join(buf)
                cur, buf = int(mm.group(2) or mm.group(3)), []
                continue
        if cur:
            buf.append(line)
    if cur:
        days[cur] = "\n".join(buf)
    return [], days


# ---------------------------------------------------------------- year pages

def year_page_title(year, topic=""):
    label = str(year) if year > 0 else f"{1 - year} BC"
    return f"{label} in {topic}" if topic else label


def year_page_candidates(year, topic=""):
    """Titles to try for a year. Wikipedia names many early years "AD 175"
    (the bare number is often the number article or a "may also refer to"
    page), and many early years redirect to a decade page such as "30s"."""
    if topic:
        return [year_page_title(year, topic)]
    if 0 < year < 1000:
        return [f"AD {year}", f"{year} (year)", str(year)]
    return [year_page_title(year)]


def is_disambiguation(wikitext):
    head = wikitext[:3000].lower()
    return (re.search(r"may (?:also )?refer to", head) or "{{disambiguation" in head or "{{disambig" in head
            or "{{number disambiguation" in head) and "== events ==" not in wikitext.lower()


def year_section(wikitext, year):
    """From a decade page, the part of its Events section about one year,
    re-headed as a page of its own (== Events ==). None if the page has no such
    section. Decade pages head each year "=== 30 AD ===", "=== AD 30 ===",
    "=== 30 ===" or "=== 30 BC ==="."""
    if year > 0:
        names = {f"{year} ad", f"ad {year}", str(year), f"{year} ce"}
    else:
        names = {f"{1 - year} bc", f"{1 - year} bce"}
    lines = wikitext.splitlines()
    out, level = None, None
    for line in lines:
        h = _heading(line)
        if h:
            txt = clean_wikitext(h[1]).strip().lower()
            if out is None:
                if txt in names:
                    out, level = ["== Events =="], h[0]
                continue
            if h[0] <= level:
                break
            out.append("=" * (h[0] - level + 2) + " " + h[1] + " " + "=" * (h[0] - level + 2))
            continue
        if out is not None:
            out.append(line)
    return "\n".join(out) if out and len(out) > 1 else None


TOPIC_CATEGORY = [(r"science|spaceflight|space|paleontology|climate", "science"),
                  (r"sport|baseball|football|cricket|olymp|tennis|chess", "sports"),
                  (r"aviation|rail|technology|computing", "tech"),
                  (r"film|music|art|literature|television|video games|comics", "other")]


def topic_category(topic):
    for pattern, cat in TOPIC_CATEGORY:
        if re.search(pattern, topic or "", re.I):
            return cat
    return "news"


def _date_prefix(raw):
    """'[[March 4]] – text' -> (month, day, rest); '[[March]] – text' -> (month, None, rest)."""
    m = re.match(rf"^\s*(?:c\.\s*)?\[?\[?({_MONTH_RE})(?:\s+(\d{{1,2}}))?(?:\]\])?"
                 rf"(?:\s*(?:–|—|-|&ndash;|&mdash;|:)\s*|\s*$)(.*)$", raw)
    if not m:
        m2 = re.match(rf"^\s*\[?\[?(\d{{1,2}})\s+({_MONTH_RE})(?:\]\])?\s*(?:–|—|-|&ndash;|:)\s*(.*)$", raw)
        if not m2:
            return None, None, raw
        return MONTHS.index(m2.group(2).lower()) + 1, int(m2.group(1)), m2.group(3)
    return MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)) if m.group(2) else None, m.group(3)


def parse_year_page(wikitext, year, topic=""):
    """Events listed on a year page, with month/day where the page gives them."""
    page = year_page_title(year, topic)
    path, out, bullets = [], [], []
    section_month = None

    def in_scope():
        top = path[0].lower() if path else ""
        if top in YEAR_SKIP_SECTIONS or any(p.lower() in YEAR_SKIP_SECTIONS for p in path):
            return False
        return top == "events" if not topic else True

    def flush():
        if not in_scope():
            bullets.clear()
            return
        parsed = []
        for depth, raw in bullets:
            mo, dy, rest = _date_prefix(raw)
            parsed.append((depth, raw, mo, dy, rest))
        for i, (depth, raw, mo, dy, rest) in enumerate(parsed):
            nxt = parsed[i + 1][0] if i + 1 < len(parsed) else 0
            if nxt > depth:            # a date or topic heading bullet; children carry the event
                continue
            m_, d_ = mo, dy
            if m_ is None:             # inherit the date from parent bullets
                for pd, praw, pmo, pdy, _ in reversed(parsed[:i]):
                    if pd < depth and pmo:
                        m_, d_ = pmo, pdy
                        break
            if m_ is None:
                m_ = section_month
            text = clean_wikitext(rest if mo else raw)
            if len(text) < 15:
                continue
            target = first_link(rest if mo else raw)
            prec = "day" if (m_ and d_) else ("month" if m_ else "year")
            note = ""
            if year < 1582 and prec == "day":
                note = "date as given by Wikipedia (Julian calendar before 1582)"
            out.append({
                "title": text, "link": article_url(target) if target else article_url(page),
                "year": year, "month": m_, "day": d_ if m_ else None, "precision": prec,
                "category": topic_category(topic), "summary": f"Listed on Wikipedia's “{page}”",
                "date_text": note,
                "uniq_key": f"wp:year:{page}:" + hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:16],
            })
        bullets.clear()

    for line in wikitext.splitlines():
        h = _heading(line)
        if h and h[0] < 9:
            flush()
            level, txt = h
            txt = clean_wikitext(txt)
            path = path[:max(0, level - 2)] + [txt]
            words = [w for w in re.split(r"[\s–—-]+", txt.lower()) if w]
            section_month = MONTHS.index(words[0]) + 1 if len(words) == 1 and words[0] in MONTHS else None
            continue
        m = re.match(r"^(\*+)\s*(.*)$", line)
        if m:
            raw = html.unescape(m.group(2).replace("&nbsp;", " "))
            # A century or decade list ("AD 7 – ...") on what should be a
            # single year's page: those bullets belong to other years.
            if not topic and re.match(r"^\s*\[?\[?(?:AD\s+)?\d{1,4}(?:\s*(?:BC|BCE|AD|CE))?\]?\]?\s*[–—-]\s", raw):
                continue
            bullets.append((len(m.group(1)), raw))
        elif line.strip() and bullets:
            flush()
    flush()
    return out


# ---------------------------------------------------------------- sources

class _WikiBase(Source):
    interval = 1.5

    def fetch_raw(self, title, redirects=2):
        r = check_response(self.client.get(RAW.format(quote(title.replace(" ", "_"), safe="/:(),'"))))
        if r.status_code == 404:
            return None
        r.raise_for_status()
        text = r.text
        m = re.match(r"\s*#REDIRECT\s*\[\[([^\]|#]+)", text, re.I)
        if m and redirects:
            return self.fetch_raw(m.group(1), redirects - 1)
        return text

    def store(self, conn, rows, page_title):
        added = 0
        for it in rows:
            added += items.add(conn, source="wikipedia", kind="event",
                               source_name=f"Wikipedia: {page_title}", **it)
        return added


class PortalSource(_WikiBase):
    name = "wikipedia-current-events"
    description = "events from Wikipedia's Portal:Current events, one unit per month"

    def prepare(self, conn):
        self.params.setdefault("start", "1994-01")
        self.params.setdefault("end", date.today().strftime("%Y-%m"))
        return self.params

    def plan(self, conn):
        y, m = map(int, self.params["start"].split("-"))
        ey, em = map(int, self.params["end"].split("-"))
        units = []
        while (y, m) <= (ey, em):
            units.append(f"{y:04d}-{m:02d}")
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return units

    def run_unit(self, conn, unit):
        y, m = map(int, unit.split("-"))
        title = portal_month_title(y, m)
        text = self.fetch_raw(title)
        added = 0
        if text:
            day_titles, day_texts = split_month_page(text, y, m)
            for d, body in day_texts.items():
                added += self.store(conn, portal_items(body, y, m, d, title), title)
            for dt in day_titles:
                dm = re.search(r"(\d{4}) (\w+) (\d{1,2})$", dt)
                body = self.fetch_raw(dt)
                if body and dm and dm.group(2).lower() in MONTHS:
                    added += self.store(conn, portal_items(
                        body, int(dm.group(1)), MONTHS.index(dm.group(2).lower()) + 1,
                        int(dm.group(3)), dt), dt)
            if day_titles or day_texts:
                return added
        # No usable month page: try each day page directly.
        d = date(y, m, 1)
        while d.month == m and d <= date.today():
            dt = portal_day_title(d)
            body = self.fetch_raw(dt)
            if body:
                added += self.store(conn, portal_items(body, y, m, d.day, dt), dt)
            d = date.fromordinal(d.toordinal() + 1)
        return added


class YearPagesSource(_WikiBase):
    name = "wikipedia-years"
    description = 'events from "<Year>" and "<Year> in <topic>" pages'

    def prepare(self, conn):
        self.params.setdefault("start_year", -2999)   # astronomical: 3000 BC
        self.params.setdefault("end_year", date.today().year)
        self.params.setdefault("topics", ["", "science", "sports", "spaceflight", "the United States"])
        return self.params

    def plan(self, conn):
        units = []
        for y in range(int(self.params["start_year"]), int(self.params["end_year"]) + 1):
            for t in self.params["topics"]:
                if t and y < 1:
                    continue         # topic pages exist only for CE years
                units.append(f"{y}|{t}")
        return units

    def run_unit(self, conn, unit):
        y, topic = unit.split("|", 1)
        y = int(y)
        for title in year_page_candidates(y, topic):
            text = self.fetch_raw(title)
            if not text or is_disambiguation(text):
                continue
            # A redirect to a decade page: keep only this year's section.
            part = None if topic else year_section(text, y)
            if part is None and not topic and re.search(r"\{\{short description[^}]*(?:decade|century|millennium)", text[:500], re.I):
                return 0          # a decade or century page with nothing under this year
            rows = parse_year_page(part or text, y, topic)
            for r in rows:
                if "Listed on Wikipedia" in r["summary"] and r["link"] == article_url(year_page_title(y, topic)):
                    r["link"] = article_url(title)
            return self.store(conn, rows, title)
        return 0
