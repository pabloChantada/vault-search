"""Date filters. A note's date is its last edit; a filter covers whole days, in local time.

A date is a day (2026-11-17), a month (2026-11), a year (2026), "today", "yesterday", or a
number of days or weeks back, today included ("7d", "2w").
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

_CALENDAR_RE = re.compile(r"([0-9]{4})(?:-([0-9]{2}))?(?:-([0-9]{2}))?")
_AGO_RE = re.compile(r"([0-9]+)([dw])")
ACCEPTED = "2026-11-17, 2026-11, 2026, today, yesterday, 7d or 2w"


def _period(text: str, today: date) -> tuple[date, date]:
    """The first day of the date `text` names, and the day after its last one."""
    day = timedelta(days=1)
    try:
        if text == "today":
            return today, today + day
        if text == "yesterday":
            return today - day, today
        if (m := _AGO_RE.fullmatch(text)) and (n := int(m[1])) > 0:
            first = today - timedelta(days=n * (7 if m[2] == "w" else 1) - 1)
            return first, first + day
        if m := _CALENDAR_RE.fullmatch(text):
            year, month = int(m[1]), int(m[2] or 1)
            first = date(year, month, int(m[3] or 1))
            if m[3]:
                return first, first + day
            if m[2] and month < 12:
                return first, date(year, month + 1, 1)
            return first, date(year + 1, 1, 1)
    except (ValueError, OverflowError):  # 2026-13, or beyond what a date can hold
        pass
    raise ValueError(f'"{text}" is not a date. Use {ACCEPTED}.')


def _timestamp(day: date) -> float:
    try:
        return datetime.combine(day, time()).timestamp()
    except (ValueError, OverflowError, OSError):  # Windows can't convert dates before 1970
        raise ValueError(f'"{day}" is out of range.') from None


def local_time(timestamp: float) -> datetime:
    """`datetime.fromtimestamp`, also for times before 1970, which NTFS keeps but Windows won't convert.

    Those take the UTC offset of 1 January 1970, which may be an hour off from the one in force then."""
    try:
        return datetime.fromtimestamp(timestamp)
    except (OSError, OverflowError, ValueError):
        return datetime.fromtimestamp(0) + timedelta(seconds=timestamp)


def date_range(
    since: str | None, until: str | None, today: date | None = None
) -> tuple[float | None, float | None]:
    """The timestamps [start, end) from the first day of `since` to the last day of `until`.

    An empty or missing date leaves that side open. Raises ValueError, with a message for the
    user, for a date it can't read or a range that ends before it starts.
    """
    today = today or date.today()
    since, until = (since or "").strip().lower(), (until or "").strip().lower()
    start = _timestamp(_period(since, today)[0]) if since else None
    end = _timestamp(_period(until, today)[1]) if until else None
    if start is not None and end is not None and start >= end:
        raise ValueError(f'"{since}" is after "{until}".')
    return start, end


def fix_date(text: str | None, today: date | None = None) -> str | None:
    """`text`, with "today", "7d" and the like turned into the day they mean now, for a filter
    that is kept for a while. Raises ValueError for a date it can't read."""
    text = (text or "").strip().lower()
    if not text or _CALENDAR_RE.fullmatch(text):
        return text or None
    return _period(text, today or date.today())[0].isoformat()


def parse_dates(text: str, today: date | None = None) -> tuple[str | None, str | None]:
    """(since, until) from what follows /date. Raises ValueError as `date_range` does.

    One date is that period, and moves on with the days: "2026-11" is that month, "today" is
    always today, "7d" the last 7 days. Two dates, or one with ".." before or after it, are a
    range, fixed when it is typed: "today 2026-12-22" would end before it starts a day later.
    """
    text = text.strip().lower()
    since: str | None
    until: str | None
    if ".." in text:
        since, until = (side.strip() for side in text.split("..", 1))
    else:
        since, _, until = (part.strip() for part in text.partition(" "))
    if ".." in text or until:
        since, until = fix_date(since, today), fix_date(until, today)
    elif not _AGO_RE.fullmatch(since):
        until = since
    if not since and not until:
        raise ValueError(f"Give a date: {ACCEPTED}.")
    date_range(since, until, today)
    return since or None, until or None


def describe_dates(since: str | None, until: str | None) -> str:
    """What `parse_dates` returned, in words: "edited in 2026-11"."""
    if since is None:
        return f"edited until {until}"
    if until is None:
        if not (m := _AGO_RE.fullmatch(since)):
            return f"edited since {since}"
        n, unit = m[1], {"d": "day", "w": "week"}[m[2]]
        return f"edited in the last {unit}" if n == "1" else f"edited in the last {n} {unit}s"
    if since != until:
        return f"edited from {since} to {until}"
    if since in ("today", "yesterday"):
        return f"edited {since}"
    return f"edited {'on' if len(since) == 10 else 'in'} {since}"
