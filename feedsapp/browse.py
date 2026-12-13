"""Browsing controls shared by every list page: date range, sort, filters,
zoom counts, and notes for empty stretches of time. Everything comes from GET
parameters so any view can be bookmarked or shared."""
import random
import time
from urllib.parse import urlencode

from . import config, hdate, lang as langs, topics
from .items import KINDS

PER_PAGE = 100
SORTS = [("new", "newest first"), ("old", "oldest first"), ("random", "random"),
         ("far", "far past first"), ("near", "near past first")]
ZOOMS = [("millennia", 1000), ("centuries", 100), ("decades", 10), ("years", 1),
         ("months", None), ("days", None)]
MAX_ZOOM_ROWS = 1000
PARAMS = ("from", "to", "sort", "seed", "cat", "type", "lang", "topic")


def random_multiplier(seed):
    """Seeded shuffle: ordering by (id * m) mod a prime gives a different
    permutation for each m. m stays below 3.2e9 so id * m fits in a signed
    64-bit integer for ids up to 2.8 billion."""
    return 1_000_000_007 + (int(seed) * 2654435761) % 2 ** 31


class Browse:
    def __init__(self, args, today=None, fixed_cat=None, keep=None):
        self.args = {k: (args.get(k) or "").strip() for k in PARAMS}
        self.keep = keep or {}       # page-specific params to carry in links (e.g. month/day)
        self.errors = []
        self.fixed_cat = fixed_cat
        self.sort = self.args["sort"] if self.args["sort"] in dict(SORTS) else "new"
        try:
            self.seed = int(self.args["seed"]) % 2 ** 31
        except ValueError:
            self.seed = random.randrange(1, 2 ** 31) if self.sort == "random" else 0
        self.cat = fixed_cat or (self.args["cat"] if self.args["cat"] in config.CATEGORIES else "")
        self.kind = self.args["type"] if self.args["type"] in KINDS else ""
        self.lang = self.args["lang"].lower() if langs.valid(self.args["lang"].lower()) else ""
        self.topic = self.args["topic"] if topics.valid(self.args["topic"]) else ""
        try:
            self.page = max(1, int(args.get("page", 1)))
        except ValueError:
            self.page = 1
        self.lo, self.hi = hdate.MIN_KEY, None
        self.explicit_to = False
        for name in ("from", "to"):
            try:
                b = hdate.period_bounds(self.args[name], today)
            except hdate.DateError as e:
                self.errors.append(str(e))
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
        for s, p in extra or []:
            sql.append(s)
            params += list(p)
        return " AND ".join(sql), params

    def order(self):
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
            f" WHERE {w} ORDER BY {o} LIMIT ? OFFSET ?",
            (*p, *op, PER_PAGE + 1, (self.page - 1) * PER_PAGE)).fetchall()
        return rows[:PER_PAGE], len(rows) > PER_PAGE

    def neighbours(self, conn, extra=None):
        """Nearest items just outside the range (for empty pages)."""
        saved = self.lo, self.hi
        self.lo, self.hi = hdate.MIN_KEY, hdate.MAX_KEY
        w, p = self.where(extra)
        self.lo, self.hi = saved
        before = conn.execute(f"SELECT i.* FROM items i WHERE {w} AND i.sort_key < ?"
                              " ORDER BY i.sort_key DESC LIMIT 1", (*p, self.lo)).fetchone()
        after = conn.execute(f"SELECT i.* FROM items i WHERE {w} AND i.sort_key > ?"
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

    def range_label(self):
        lo = "the beginning" if self.lo <= hdate.MIN_KEY else label_for_key(self.lo)
        hi = "the end of time" if self.hi >= hdate.MAX_KEY else label_for_key(self.hi)
        return lo, hi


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


def zoom_counts(conn, b, unit, extra=None, ttl=300):
    """[(label, count, query string)] per period, in the page's time order."""
    w, p = b.where(extra)
    if unit in ("months", "days"):
        w += " AND i.month IS NOT NULL" + (" AND i.day IS NOT NULL" if unit == "days" else "")
    order = "ASC" if b.sort in ("old", "far") else "DESC"
    sql = (f"SELECT {bucket_sql(unit)} AS b, COUNT(*) AS n FROM items i WHERE {w}"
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
