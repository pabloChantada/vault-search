"""What the date filters accept, and the exact times they stand for."""
from datetime import date, datetime, timedelta

import pytest

from vaultsearch.core.dates import date_range, describe_dates, parse_dates

TODAY = date(2026, 12, 22)


def ts(*args):
    return datetime(*args).timestamp()  # local time, as the filters


@pytest.mark.parametrize(
    ("since", "until", "expected"),
    [
        (None, None, (None, None)),
        ("", "  ", (None, None)),  # what an MCP client may send for "no date"
        ("2026-11-17", "2026-11-17", (ts(2026, 11, 17), ts(2026, 11, 18))),  # the whole day
        ("2026-11", "2026-11", (ts(2026, 11, 1), ts(2026, 12, 1))),
        ("2026-12", "2026-12", (ts(2026, 12, 1), ts(2027, 1, 1))),
        ("2025", "2026-02", (ts(2025, 1, 1), ts(2026, 3, 1))),
        ("2024-02-29", None, (ts(2024, 2, 29), None)),
        (None, "2026-11-17", (None, ts(2026, 11, 18))),
        ("today", "TODAY", (ts(2026, 12, 22), ts(2026, 12, 23))),
        ("yesterday", None, (ts(2026, 12, 21), None)),
        ("1d", None, (ts(2026, 12, 22), None)),  # today counts as one of the days
        ("7d", None, (ts(2026, 12, 16), None)),
        ("2w", None, (ts(2026, 12, 9), None)),
    ],
)
def test_dates_become_whole_local_days(since, until, expected):
    assert date_range(since, until, today=TODAY) == expected


@pytest.mark.parametrize("bad", ["2026-13", "2026-02-30", "17/11/2026", "soon", "0d", "7", "26-11", "9" * 30 + "d"])
def test_a_bad_date_says_what_is_accepted(bad):
    with pytest.raises(ValueError, match="2026-11-17") as e:
        date_range(bad, None, today=TODAY)
    assert bad in str(e.value)


def test_a_range_must_not_be_backwards():
    with pytest.raises(ValueError, match="after"):
        date_range("2026-12", "2026-11", today=TODAY)


def test_what_is_typed_after_the_date_command():
    assert parse_dates("2026-11") == ("2026-11", "2026-11")  # that month, not since that month
    assert parse_dates("Today") == ("today", "today")
    assert parse_dates("7d") == ("7d", None)
    assert parse_dates("2026-11-01 2026-11-15") == ("2026-11-01", "2026-11-15")
    assert parse_dates("2026-11-01..2026-11-15") == ("2026-11-01", "2026-11-15")
    for bad in ("soon", "2026-11 2026-10", "2026 2026 2026", "", "..", "2026..2026..2026", "2026 2026.."):
        with pytest.raises(ValueError):
            parse_dates(bad)


def test_open_ranges():
    assert parse_dates("2026-11-01..") == ("2026-11-01", None)
    assert parse_dates("..2026-11-15") == (None, "2026-11-15")
    assert describe_dates("2026-11-01", None) == "edited since 2026-11-01"
    assert describe_dates(None, "2026-11-15") == "edited until 2026-11-15"


def test_a_range_is_fixed_when_typed_and_a_single_date_moves_on():
    assert parse_dates("today 2026-12-22", TODAY) == ("2026-12-22", "2026-12-22")
    assert parse_dates("7d..yesterday", TODAY) == ("2026-12-16", "2026-12-21")
    assert parse_dates("today..", TODAY) == ("2026-12-22", None)
    assert parse_dates("7d", TODAY) == ("7d", None)


@pytest.mark.parametrize(
    "text", ["today 2026-12-22", "yesterday 2026-12", "2w 2026", "1d..today", "today", "7d", "..2w"]
)
def test_what_was_valid_when_typed_stays_valid(text):
    # The app may stay open for days, and it reads the dates again on every search
    since, until = parse_dates(text, TODAY)
    for days in range(400):
        date_range(since, until, today=TODAY + timedelta(days=days))


def test_dates_read_naturally():
    assert describe_dates("2026-11", "2026-11") == "edited in 2026-11"
    assert describe_dates("2026-11-17", "2026-11-17") == "edited on 2026-11-17"
    assert describe_dates("today", "today") == "edited today"
    assert describe_dates("7d", None) == "edited in the last 7 days"
    assert describe_dates("1w", None) == "edited in the last week"
    assert describe_dates("2026-11", "2026-12-05") == "edited from 2026-11 to 2026-12-05"
