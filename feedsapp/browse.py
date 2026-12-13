"""Browsing controls shared by every list page: date range, sort, filters,
zoom counts, and notes for empty stretches of time. Everything comes from GET
parameters so any view can be bookmarked or shared."""
import random
import time
from urllib.parse import urlencode

import re

from . import areas, config, hdate, lang as langs, search, topics
from .items import KINDS

PER_PAGE = 100
SORTS = [("best", "best match"), ("new", "newest first"), ("old", "oldest first"), ("random", "random"),
         ("far", "far past first"), ("near", "near past first")]
ZOOMS = [("millennia", 1000), ("centuries", 100), ("decades", 10), ("years", 1),
         ("months", None), ("days", None)]
MAX_ZOOM_ROWS = 1000
PARAMS = ("q", "src", "from", "to", "sort", "seed", "cat", "type", "lang", "topic", "area")
MAX_COUNT = 1000
# Recent decades and centuries offered as one-tap date links.
DATE_LINKS = [("2020s", "2020s"), ("2010s", "2010s"), ("2000s", "2000s"), ("1990s", "1990s"),
              ("20th century", "20th century"), ("19th century", "19th century")]


def random_multiplier(seed):
    """Seeded shuffle: ordering by (id * m) mod a prime gives a different
    permutation for each m. m stays below 3.2e9 so id * m fits in a signed
    64-bit integer for ids up to 2.8 billion."""
    return 1_000_000_007 + (int(seed) * 2654435761) % 2 ** 31


class Browse:
    def __init__(self, args, today=None, fixed_cat=None, keep=None, dialect="sqlite"):
        self.args = {k: (args.get(k) or "").strip() for k in PARAMS}
        self.dialect = dialect
        self.args["q"] = search.clean(self.args["q"])
        self.args["src"] = self.args["src"][:100]
        self.q = self.args["q"] if search.has_terms(self.args["q"]) else ""
        self.src = self.args["src"].lower()
        self.suggestions = {}      # param -> a corrected value we can read
        self.keep = keep or {}       # page-specific params to carry in links (e.g. month/day)
        self.errors = []
        self.fixed_cat = fixed_cat
        sorts = dict(SORTS)
        self.sort = self.args["sort"] if self.args["sort"] in sorts else ("best" if self.q else "new")
        if self.sort == "best" and not self.q:
            self.sort = "new"
        try:
            self.seed = int(self.args["seed"]) % 2 ** 31
        except ValueError:
            self.seed = random.randrange(1, 2 ** 31) if self.sort == "random" else 0
        self.cat = fixed_cat or (self.args["cat"] if self.args["cat"] in config.CATEGORIES else "")
        self.kind = self.args["type"] if self.args["type"] in KINDS else ""
        self.lang = self.args["lang"].lower() if langs.valid(self.args["lang"].lower()) else ""
        self.topic = self.args["topic"] if topics.valid(self.args["topic"]) else ""
        self.area = self.args["area"] if areas.valid(self.args["area"]) else ""
        try:
            self.page = min(10000, max(1, int(args.get("page", 1))))
        except ValueError:
            self.page = 1
        self.lo, self.hi = hdate.MIN_KEY, None
        self.explicit_to = False
        for name in ("from", "to"):
            try:
                b = hdate.period_bounds(self.args[name], today)
            except hdate.DateError as e:
                self.errors.append(f"'{name}': {e}")
                fix = suggest_date(self.args[name], today)
                if fix:
                    self.suggestions[name] = fix
                b = None
            if b and name == "from":
                self.lo = b[0]
            elif b and name == "to":
                self.hi, self.explicit_to = b[1], True
        if self.hi is None:
            # Without an explicit "to", stop at the end of today so scheduled
            # future events don't crowd out today's news.
            self.hi = hdate.period_bounds("today", today)[1]
        if self.lo > self.hi:
            self.errors.append("'from' is after 'to'")

    # -------------------------------------------------------------- SQL

    def where(self, extra=None):
        """WHERE clause and params; `extra` is [(sql, params)] from the page."""
        sql, params = ["i.sort_key BETWEEN ? AND ?"], [self.lo, self.hi]
        if self.cat:
            sql.append("i.category = ?")
            params.append(self.cat)
        if self.kind:
            sql.append("i.kind = ?")
            params.append(self.kind)
        if self.lang:
            sql.append("i.lang = ?")
            params.append(self.lang)
        if self.topic:
            sql.append("i.topic = ?")
            params.append(self.topic)
        if self.area:
            s, p = areas.where([self.area])
            sql.append(s)
            params += p
        if self.q:
            s, p = search.where(self.dialect, self.q)
            sql.append(s)
            params += p
        if self.src:
            like = f"%{self.src}%"
            sql.append("(i.feed_id IN (SELECT id FROM feeds WHERE lower(title) LIKE ?)"
                       " OR lower(i.source_name) LIKE ?)")
            params += [like, like]
        for s, p in extra or []:
            sql.append(s)
            params += list(p)
        return " AND ".join(sql), params

    def count(self, conn, extra=None):
        """Items matching, counted up to MAX_COUNT + 1 (shown as 1,000+)."""
        w, p = self.where(extra)
        return conn.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM items i WHERE {w} LIMIT ?) x",  # values are ? parameters  # nosec B608
                            (*p, MAX_COUNT + 1)).fetchone()[0]

    def active(self, topic_label=None):
        """[(label, link that removes it)] for the filters in use."""
        out = []
        if self.q:
            out.append((f"“{self.q}”", self.qs(q=None, sort=None if self.sort == "best" else self.sort, page=None)))
        if self.src:
            out.append((f"source: {self.args['src']}", self.qs(src=None, page=None)))
        if self.cat and not self.fixed_cat:
            out.append((self.cat, self.qs(cat=None, page=None)))
        if self.topic:
            out.append((topic_label(self.topic) if topic_label else self.topic, self.qs(topic=None, page=None)))
        if self.area:
            out.append((areas.label(self.area), self.qs(area=None, page=None)))
        if self.kind:
            out.append((KINDS[self.kind] + "s" if not KINDS[self.kind].endswith("s") else KINDS[self.kind],
                        self.qs(type=None, page=None)))
        if self.lang:
            out.append((langs.name(self.lang), self.qs(lang=None, page=None)))
        if (self.args["from"] or self.args["to"]) and not self.errors:
            lo, hi = self.range_label()
            out.append((f"{lo} – {hi}", self.qs(**{"from": None, "to": None, "page": None})))
        default = "best" if self.q else "new"
        if self.sort != default:
            out.append((dict(SORTS)[self.sort], self.qs(sort=None, seed=None, page=None)))
        return out

    def more_open(self):
        """Whether the "more filters" fold starts open."""
        return bool(self.src or self.kind or self.lang or self.area or self.args["sort"])

    def order(self):
        if self.sort == "best" and self.q:
            return search.rank_order(self.dialect, self.q)
        if self.sort == "old":
            return "i.sort_key ASC, i.id ASC", []
        if self.sort == "random":
            return "((i.id * ?) % 4294967291), i.id", [random_multiplier(self.seed)]
        now_key = now_sort_key()
        if self.sort == "near":
            return "abs(i.sort_key - ?) ASC, i.id", [now_key]
        if self.sort == "far":
            return "abs(i.sort_key - ?) DESC, i.id", [now_key]
        return "i.sort_key DESC, i.id DESC", []

    def items(self, conn, extra=None):
        w, p = self.where(extra)
        o, op = self.order()
        rows = conn.execute(
            "SELECT i.*, f.title AS feed_title FROM items i LEFT JOIN feeds f ON f.id = i.feed_id"
            f" WHERE {w} ORDER BY {o} LIMIT ? OFFSET ?",  # values are ? parameters  # nosec B608
            (*p, *op, PER_PAGE + 1, (self.page - 1) * PER_PAGE)).fetchall()
        return rows[:PER_PAGE], len(rows) > PER_PAGE

    def neighbours(self, conn, extra=None):
        """Nearest items just outside the range (for empty pages)."""
        saved = self.lo, self.hi
        self.lo, self.hi = hdate.MIN_KEY, hdate.MAX_KEY
        w, p = self.where(extra)
        self.lo, self.hi = saved
        before = conn.execute(f"SELECT i.* FROM items i WHERE {w} AND i.sort_key < ?"  # values are ? parameters  # nosec B608
                              " ORDER BY i.sort_key DESC LIMIT 1", (*p, self.lo)).fetchone()
        after = conn.execute(f"SELECT i.* FROM items i WHERE {w} AND i.sort_key > ?"  # values are ? parameters  # nosec B608
                             " ORDER BY i.sort_key ASC LIMIT 1", (*p, self.hi)).fetchone()
        return before, after

    # -------------------------------------------------------------- URLs

    def qs(self, **over):
        a = {k: str(v) for k, v in self.keep.items()}
        a.update({k: v for k, v in self.args.items() if v})
        if self.sort == "random":
            a["seed"] = str(self.seed)
        if self.fixed_cat:
            a.pop("cat", None)
        for k, v in over.items():
            if v is None or v == "":
                a.pop(k, None)
            else:
                a[k] = str(v)
        return "?" + urlencode(a) if a else "?"

    def qs_keep_only(self):
        """The query string with every filter removed (page-specific params kept)."""
        a = {k: str(v) for k, v in self.keep.items()}
        return "?" + urlencode(a) if a else ""

    def range_label(self):
        lo = "the beginning" if self.lo <= hdate.MIN_KEY else label_for_key(self.lo)
        hi = "the end of time" if self.hi >= hdate.MAX_KEY else label_for_key(self.hi)
        return lo, hi


def suggest_date(text, today=None):
    """A value close to an unreadable date that we can read, or None:
    '1,865' or '186 5' -> 1865, '60s' -> 1960s, '44 b.c.' -> 44 bc."""
    t = (text or "").strip().lower()
    tries = [re.sub(r"\s*b\.?\s*c\.?\s*e?\.?$", " bce", t),
             re.sub(r"[\s,']", "", t),
             re.sub(r"a\.?\s*d\.?$", "", t).strip()]
    m = re.fullmatch(r"'?(\d0)'?s", t)
    if m:
        tries.insert(0, f"19{m.group(1)}s")
    m = re.search(r"-?\d{1,4}", t)
    if m:
        tries.append(m.group(0))
    for c in tries:
        if c and c != t:
            try:
                if hdate.period_bounds(c, today):
                    return c
            except hdate.DateError:
                pass
    return None


def now_sort_key():
    y, m, d, s = hdate.from_unix(time.time())
    return hdate.sort_key(y, m, d, s)


def label_for_key(key):
    y = hdate.key_year(key)
    rest = key - y * 16 * 32 * 86400
    month, rest = divmod(rest, 32 * 86400)
    day = rest // 86400
    if 1 <= month <= 12 and day:
        return hdate.format_date(y, month, day, None, "day")
    if abs(y) > 100000:
        return hdate.format_date(y, precision="million years")
    return hdate.year_label(y)


def period_link_for(row):
    """from/to values for the natural period around an item."""
    y = row["year"]
    p = row["precision"]
    if p in ("second", "day") and row["month"] and row["day"]:
        v = f"{y}-{row['month']:02d}-{row['day']:02d}" if y > 0 else None
        if v:
            return v, v
    if p in ("decade", "century", "millennium") and y > 0:
        size = {"decade": 10, "century": 100, "millennium": 1000}[p]
        start = (y // size) * size
        return str(start), str(start + size - 1)
    return hdate.year_param(y), hdate.year_param(y)


# ---------------------------------------------------------------- gaps

def with_gaps(rows, sort):
    """Insert 'no items between X and Y' notes into time-sorted lists where
    neighbouring items are far apart relative to how long ago they were."""
    out, prev = [], None
    now_year = hdate.current_year()
    for r in rows:
        if prev is not None and sort in ("new", "old"):
            a, b = sorted((prev["year"], r["year"]))
            span = b - a
            distance = now_year - b
            if span >= 10 and span > 0.1 * max(distance, 1):
                first, second = (prev, r) if sort == "old" else (r, prev)
                out.append(("gap", hdate.format_row(first), hdate.format_row(second)))
        out.append(("item", r))
        prev = r
    return out


# ---------------------------------------------------------------- zoom

def bucket_sql(unit):
    size = dict(ZOOMS).get(unit)
    if size:
        if size == 1:
            return "i.year"
        return f"CASE WHEN i.year > 0 THEN i.year / {size} ELSE -1 - ((1 - i.year) / {size}) END"
    if unit == "months":
        return "i.year * 16 + i.month"
    return "(i.year * 16 + i.month) * 32 + i.day"


def bucket_info(unit, b):
    """(label, from, to) for a bucket value."""
    size = dict(ZOOMS).get(unit)
    if unit == "years":
        return hdate.year_label(b), hdate.year_param(b), hdate.year_param(b)
    if size:
        if b >= 0:
            start = max(1, b * size)
            end = b * size + size - 1
            if size == 1000 or b == 0:      # "1000s" would read as a decade
                label = f"{start}–{end}"
            else:
                label = f"{b * size}s"
            return label, str(start), str(end)
        q = -1 - b                          # bce numbers q*size .. q*size+size-1
        lo_bce, hi_bce = q * size + size - 1, max(1, q * size)
        if hi_bce > 10000:
            label = "c. " + hdate.years_ago_label(hdate.current_year() + (lo_bce + hi_bce) // 2)
        elif size == 1000 or q == 0:
            label = f"{lo_bce}–{hi_bce} BCE"
        else:
            label = f"{q * size}s BCE"
        return label, f"{lo_bce} bce", f"{hi_bce} bce"
    if unit == "months":
        y, m = divmod(b, 16)
        v = f"{y}-{m:02d}" if y > 0 else f"-{1 - y}-{m:02d}"
        return f"{hdate.MONTHS[m - 1]} {hdate.year_label(y)}", v, v
    ym, d = divmod(b, 32)
    y, m = divmod(ym, 16)
    v = f"{y}-{m:02d}-{d:02d}" if y > 0 else f"-{1 - y}-{m:02d}-{d:02d}"
    return hdate.format_date(y, m, d, None, "day"), v, v


_zoom_cache = {}
_facet_cache = {}
FACET_TTL = 300
# Menu name -> (Browse attribute, column) for counts that follow the filters.
FACETS = {"cat": ("cat", "category"), "topic": ("topic", "topic"),
          "type": ("kind", "kind"), "lang": ("lang", "lang")}


def facet_counts(conn, b, extra=None):
    """{menu: {value: count}} for categories, topics, kinds and languages,
    each counted under every other filter in use (but not its own, so the
    other choices in a menu show what picking them would give). Menus whose
    own filter isn't set share one WHERE clause, so on PostgreSQL they are
    counted in a single pass with GROUPING SETS. Cached for five minutes."""
    groups = {}          # (where, params) -> [(menu, column)]
    for menu, (attr, col) in FACETS.items():
        if menu == "cat" and b.fixed_cat:
            continue
        saved = getattr(b, attr)
        setattr(b, attr, "")
        try:
            w, p = b.where(extra)
        finally:
            setattr(b, attr, saved)
        groups.setdefault((w, tuple(p)), []).append((menu, col))
    out = {}
    for (w, p), menus in groups.items():
        key = (w, p, tuple(menus))
        hit = _facet_cache.get(key)
        if hit and time.time() - hit[0] < FACET_TTL:
            out.update(hit[1])
            continue
        counts = {m: {} for m, _ in menus}
        if conn.dialect == "postgres" and len(menus) > 1:
            cols = ", ".join(f"i.{c}" for _, c in menus)
            sets = ", ".join(f"(i.{c})" for _, c in menus)
            for r in conn.execute(f"SELECT {cols}, COUNT(*) AS n FROM items i WHERE {w}"  # values are ? parameters  # nosec B608
                                  f" GROUP BY GROUPING SETS ({sets})", p).fetchall():
                for m, c in menus:
                    if r[c]:
                        counts[m][r[c]] = r["n"]
                        break
        else:
            for m, c in menus:
                counts[m] = {r["v"]: r["n"] for r in conn.execute(
                    f"SELECT i.{c} AS v, COUNT(*) AS n FROM items i WHERE {w} GROUP BY i.{c}", p).fetchall()  # values are ? parameters  # nosec B608
                    if r["v"]}
        if len(_facet_cache) > 2000:
            _facet_cache.clear()
        _facet_cache[key] = (time.time(), counts)
        out.update(counts)
    return out


def zoom_counts(conn, b, unit, extra=None, ttl=300):
    """[(label, count, query string)] per period, in the page's time order."""
    w, p = b.where(extra)
    if unit in ("months", "days"):
        w += " AND i.month IS NOT NULL" + (" AND i.day IS NOT NULL" if unit == "days" else "")
    order = "ASC" if b.sort in ("old", "far") else "DESC"
    sql = (f"SELECT {bucket_sql(unit)} AS b, COUNT(*) AS n FROM items i WHERE {w}"  # values are ? parameters  # nosec B608
           f" GROUP BY 1 ORDER BY 1 {order} LIMIT {MAX_ZOOM_ROWS + 1}")
    key = (sql, tuple(p))
    hit = _zoom_cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        rows = hit[1]
    else:
        rows = [(r[0], r[1]) for r in conn.execute(sql, p).fetchall()]
        if len(_zoom_cache) > 500:
            _zoom_cache.clear()
        _zoom_cache[key] = (time.time(), rows)
    out = []
    for bv, n in rows[:MAX_ZOOM_ROWS]:
        label, f, t = bucket_info(unit, bv)
        out.append((label, n, b.qs(**{"from": f, "to": t, "page": None})))
    return out, len(rows) > MAX_ZOOM_ROWS
