"""Historical dates: any year from the Big Bang to the far future.

Years are astronomical (1 BCE = 0, 2 BCE = -1). A date is (year, month, day,
seconds-since-midnight) with month/day/seconds optional, plus a precision.
`sort_key` packs it into one signed 64-bit integer that orders correctly and
stays inside int64 for |year| up to 1e11.
"""
import re
from datetime import date, datetime, timedelta, timezone

PRECISIONS = ["second", "day", "month", "year", "decade", "century",
              "millennium", "million years", "billion years"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july",
               "august", "september", "october", "november", "december"]
YEAR_LIMIT = 10 ** 11
MIN_KEY = -(2 ** 63) + 1
MAX_KEY = 2 ** 63 - 1


def sort_key(year, month=None, day=None, seconds=None):
    year = max(-YEAR_LIMIT, min(YEAR_LIMIT, int(year)))
    return ((year * 16 + (month or 0)) * 32 + (day or 0)) * 86400 + (seconds or 0)


def from_unix(ts):
    dt = datetime.fromtimestamp(int(ts), timezone.utc)
    return dt.year, dt.month, dt.day, dt.hour * 3600 + dt.minute * 60 + dt.second


def to_unix(year, month, day, seconds=0):
    return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp()) + (seconds or 0)


def current_year():
    return datetime.now(timezone.utc).year


# ---------------------------------------------------------------- labels

def ordinal(n):
    if 10 <= n % 100 <= 20:
        suf = "th"
    else:
        suf = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def year_label(year):
    """1865 -> '1865', 0 -> '1 BCE', -499 -> '500 BCE'."""
    if year > 0:
        return f"{year:,}" if year >= 100000 else str(year)
    bce = 1 - year
    return (f"{bce:,}" if bce >= 10000 else str(bce)) + " BCE"


def years_ago_label(ago):
    """Round to 3 significant figures: 4,540,000,000 -> '4.54 billion years ago'."""
    ago = max(1, ago)
    if ago >= 1e9:
        return f"{ago / 1e9:.3g} billion years ago"
    if ago >= 1e6:
        return f"{ago / 1e6:.3g} million years ago"
    digits = len(str(int(ago)))
    rounded = int(round(ago, -(digits - 3))) if digits > 3 else int(ago)
    return f"{rounded:,} years ago"


def _span_label(year, size, word):
    """Century / millennium label in conventional (historical) numbering."""
    if year > 0:
        return f"{ordinal((year - 1) // size + 1)} {word}"
    return f"{ordinal((-year) // size + 1)} {word} BCE"


def format_date(year, month=None, day=None, seconds=None, precision="day",
                uncertain=False, now_year=None):
    """Show a date only as precisely as it is known."""
    now_year = now_year or current_year()
    c = "c. " if uncertain else ""
    if precision in ("billion years", "million years"):
        return "c. " + years_ago_label(now_year - year)
    if precision == "millennium":
        if year < -9999:
            return "c. " + years_ago_label(now_year - year)
        return c + _span_label(year, 1000, "millennium")
    if precision == "century":
        return c + _span_label(year, 100, "century")
    if precision == "decade":
        if year > 0:
            return f"{c}{year // 10 * 10}s"
        return f"{c}{(1 - year) // 10 * 10}s BCE"
    if precision == "year" or not month:
        return c + year_label(year)
    if precision == "month" or not day:
        return f"{c}{MONTHS[month - 1]} {year_label(year)}"
    s = f"{c}{MONTHS[month - 1]} {day}, {year_label(year)}"
    if precision == "second" and seconds is not None:
        s += f", {seconds // 3600:02d}:{seconds % 3600 // 60:02d} UTC"
    return s


def format_row(r, now=None):
    return format_date(r["year"], r["month"], r["day"], r["seconds"], r["precision"],
                       bool(r["uncertain"]))


# ---------------------------------------------------------------- user input

class DateError(ValueError):
    pass


def _day_after(y, m, d):
    try:
        nd = date(y, m, d) + timedelta(days=1)
        return nd.year, nd.month, nd.day
    except (ValueError, OverflowError):
        return None


def period_bounds(text, today=None):
    """Parse a 'from' or 'to' value into (start_key, end_key) for the whole
    period it names. Returns None for empty input; raises DateError.

    Accepts: 1865 | -500 | 500 bce | 44 BC | 1865-03 | 1865-03-04 | -44-03-15
             1960s | 1800s (century) | 19th century | 5th century bce
             66 million years ago | 4.5 bya | 12000 years ago
             today | this week | this month | this year | this decade |
             this century | all time
    Negative years mean BCE (-500 = 500 BCE), as people write them.
    """
    t = (text or "").strip().lower()
    if not t:
        return None
    today = today or datetime.now(timezone.utc).date()
    y = today.year

    def year_span(a, b):
        return sort_key(a), sort_key(b + 1) - 1

    if t in ("all", "all time", "always"):
        return MIN_KEY, MAX_KEY
    if t in ("today", "now"):
        nxt = today + timedelta(days=1)
        return sort_key(y, today.month, today.day), sort_key(nxt.year, nxt.month, nxt.day) - 1
    if t == "this week":
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=7)
        return sort_key(start.year, start.month, start.day), sort_key(end.year, end.month, end.day) - 1
    if t == "this month":
        return sort_key(y, today.month), sort_key(y, today.month + 1) - 1
    if t == "this year":
        return year_span(y, y)
    if t == "this decade":
        return year_span(y // 10 * 10, y // 10 * 10 + 9)
    if t == "this century":
        start = (y - 1) // 100 * 100 + 1
        return year_span(start, start + 99)
    if t == "this millennium":
        start = (y - 1) // 1000 * 1000 + 1
        return year_span(start, start + 999)

    m = re.fullmatch(r"([\d.,]+)\s*(billion|bn|b|million|m|thousand|k)?\s*(years ago|yrs ago|ya)", t) \
        or re.fullmatch(r"([\d.,]+)\s*(b|m|k)(ya)", t)
    if m:
        num = m.group(1).replace(",", "")
        mult = {"billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "m": 1e6,
                "thousand": 1e3, "k": 1e3, None: 1}[m.group(2)]
        try:
            val = float(num)
        except ValueError:
            raise DateError(f"can't read {text!r}")
        decimals = len(num.split(".")[1]) if "." in num else 0
        half = 0.5 * mult / (10 ** decimals) if mult > 1 else 0
        centre = y - val * mult
        return year_span(int(centre - half), int(centre + half))

    m = re.fullmatch(r"(\d+)(st|nd|rd|th)\s+(century|millennium)\s*(bce|bc|ce|ad)?", t)
    if m:
        n, size = int(m.group(1)), 100 if m.group(3) == "century" else 1000
        if m.group(4) in ("bce", "bc"):
            # 5th century BCE = 500..401 BCE = astronomical -499..-400
            return year_span(1 - n * size, 1 - ((n - 1) * size + 1))
        return year_span((n - 1) * size + 1, n * size)

    m = re.fullmatch(r"(\d+)s\s*(bce|bc)?", t)
    if m:
        start = int(m.group(1))
        size = 100 if start % 100 == 0 and start >= 100 else 10
        if m.group(2):
            # "400s BCE" = 499..400 BCE
            return year_span(1 - (start + size - 1), 1 - start)
        return year_span(start, start + size - 1)

    m = re.fullmatch(r"(-?\d+)(?:-(\d{1,2}))?(?:-(\d{1,2}))?\s*(bce|bc|b\.c\.e?\.?|ce|ad|a\.d\.)?", t)
    if m:
        n = int(m.group(1))
        era = (m.group(4) or "").replace(".", "")
        if n == 0:
            raise DateError("there is no year 0; use 1 bce or 1")
        if era in ("bce", "bc") or n < 0:
            year = 1 - abs(n)
        else:
            year = n
        month = int(m.group(2)) if m.group(2) else None
        day = int(m.group(3)) if m.group(3) else None
        if month is not None and not 1 <= month <= 12:
            raise DateError(f"bad month in {text!r}")
        if day is not None and not 1 <= day <= 31:
            raise DateError(f"bad day in {text!r}")
        if day:
            return sort_key(year, month, day), sort_key(year, month, day + 1) - 1
        if month:
            return sort_key(year, month), sort_key(year, month + 1) - 1
        return year_span(year, year)

    raise DateError(f"can't read date {text!r}; try 1865, 500 bce, 1865-03-04, 1960s or today")


def key_year(key):
    """The year a sort key falls in."""
    return key // (16 * 32 * 86400)


def year_param(year):
    """A year as typed in the from/to boxes: 1865, '500 bce'."""
    return str(year) if year > 0 else f"{1 - year} bce"


# ---------------------------------------------------------------- calendars

def _jdn_from_gregorian(y, m, d):
    a = (14 - m) // 12
    yy, mm = y + 4800 - a, m + 12 * a - 3
    return d + (153 * mm + 2) // 5 + 365 * yy + yy // 4 - yy // 100 + yy // 400 - 32045


def gregorian_to_julian(y, m, d):
    """Proleptic Gregorian -> Julian calendar (astronomical years)."""
    j = _jdn_from_gregorian(y, m, d)
    c = j + 32082
    dd = (4 * c + 3) // 1461
    e = c - 1461 * dd // 4
    mm = (5 * e + 2) // 153
    day = e - (153 * mm + 2) // 5 + 1
    month = mm + 3 - 12 * (mm // 10)
    year = dd - 4800 + mm // 10
    return year, month, day
