from datetime import date

import pytest

from feedsapp import hdate
from feedsapp.hdate import format_date as fd

TODAY = date(2026, 12, 11)


@pytest.mark.parametrize("args,expected", [
    ((1865, 3, 4, None, "day"), "Mar 4, 1865"),
    ((1865, 3, None, None, "month"), "Mar 1865"),
    ((1865, None, None, None, "year"), "1865"),
    ((-499, None, None, None, "year", True), "c. 500 BCE"),
    ((0, None, None, None, "year"), "1 BCE"),
    ((-43, 3, 15, None, "day"), "Mar 15, 44 BCE"),
    ((1960, None, None, None, "decade"), "1960s"),
    ((1850, None, None, None, "century"), "19th century"),
    ((-450, None, None, None, "century"), "5th century BCE"),
    ((1500, None, None, None, "millennium"), "2nd millennium"),
    ((-1500, None, None, None, "millennium"), "2nd millennium BCE"),
    ((2026 - 4_540_000_000, None, None, None, "billion years"), "c. 4.54 billion years ago"),
    ((2026 - 66_000_000, None, None, None, "million years"), "c. 66 million years ago"),
    ((2026 - 300_000, None, None, None, "millennium"), "c. 300,000 years ago"),
    ((2026, 12, 11, 3725, "second"), "Dec 11, 2026, 01:02 UTC"),
    ((2001, 9, None, None, "day"), "Sep 2001"),   # missing day: never invent one
])
def test_format_never_overstates(args, expected):
    assert fd(*args, now_year=2026) == expected


def test_sort_key_orders_all_time():
    dates = [(2026 - 13_787_000_000,), (2026 - 66_000_000,), (-43, 3, 15), (-43, 3, 16),
             (0,), (1, 1, 1), (1865,), (1865, 3), (1865, 3, 4), (1865, 3, 4, 100), (1865, 3, 5), (1866,)]
    keys = [hdate.sort_key(*d) for d in dates]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)
    assert all(hdate.MIN_KEY < k < hdate.MAX_KEY for k in keys)
    assert hdate.sort_key(-10 ** 11) > -(2 ** 63)


@pytest.mark.parametrize("text,lo_year,hi_year", [
    ("1865", 1865, 1865), ("500 bce", -499, -499), ("-500", -499, -499), ("44 BC", -43, -43),
    ("1960s", 1960, 1969), ("1800s", 1800, 1899), ("400s bce", -498, -399),
    ("19th century", 1801, 1900), ("5th century bce", -499, -400),
    ("this year", 2026, 2026), ("this century", 2001, 2100),
])
def test_period_bounds(text, lo_year, hi_year):
    lo, hi = hdate.period_bounds(text, TODAY)
    assert hdate.key_year(lo) == lo_year and hdate.key_year(hi) == hi_year


def test_period_bounds_days_and_deep_time():
    lo, hi = hdate.period_bounds("1865-03-04", TODAY)
    assert lo == hdate.sort_key(1865, 3, 4) and hi == hdate.sort_key(1865, 3, 5) - 1
    assert hdate.sort_key(1865, 3, 4, 86399) <= hi
    lo, hi = hdate.period_bounds("today", TODAY)
    assert lo == hdate.sort_key(2026, 12, 11)
    lo, hi = hdate.period_bounds("this week", TODAY)    # Mon Dec 7 .. Sun Dec 13
    assert lo == hdate.sort_key(2026, 12, 7) and hi == hdate.sort_key(2026, 12, 14) - 1
    lo, hi = hdate.period_bounds("4.5 billion years ago", TODAY)
    earth = hdate.sort_key(2026 - 4_540_000_000)       # 4.5 means 4.45..4.55
    assert lo <= earth <= hi and not lo <= hdate.sort_key(2026 - 4_568_000_000) <= hi
    lo, hi = hdate.period_bounds("66 mya", TODAY)
    assert lo <= hdate.sort_key(2026 - 66_000_000) <= hi
    assert hdate.period_bounds("all time", TODAY) == (hdate.MIN_KEY, hdate.MAX_KEY)
    assert hdate.period_bounds("", TODAY) is None
    for bad in ("0", "1865-13", "next tuesday"):
        with pytest.raises(hdate.DateError):
            hdate.period_bounds(bad, TODAY)


def test_julian_conversion():
    assert hdate.gregorian_to_julian(1582, 10, 15) == (1582, 10, 5)
    assert hdate.gregorian_to_julian(-43, 3, 13) == (-43, 3, 15)   # Ides of March, 44 BCE
