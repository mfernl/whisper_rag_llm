"""Dates for the agent (spec 007 AC-3.6, AC-3.7): the calendar the LLM reads "last Tuesday"
from, and the UTC limits of the local days it chooses. Pure functions: the current time and
the time zone are parameters."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

CALENDAR_DAYS = 14

# strftime("%A") would give the names in the language of the server.
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _describe(day: date) -> dict[str, str]:
    return {"date": day.isoformat(), "weekday": WEEKDAYS[day.weekday()]}


def calendar_for(now: datetime, zone: ZoneInfo) -> dict:
    """Today and the 14 days before it in `zone`, the most recent first, ready for JSON.
    `now` must have a time zone. The LLM only has to look a weekday up, not calculate it."""
    today = now.astimezone(zone).date()
    return {
        "today": _describe(today),
        "time_zone": zone.key,
        "previous_days": [_describe(today - timedelta(days=n))
                          for n in range(1, CALENDAR_DAYS + 1)],
    }


def _midnight_utc(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone).astimezone(timezone.utc)


def day_range_utc(date_from: date | None, date_to: date | None,
                  zone: ZoneInfo) -> tuple[datetime | None, datetime | None]:
    """Turn local days, both included, into `(start, before)` in UTC, to filter with
    start <= moment < before. A missing date leaves its side open (None).

    The day after date_to is calculated on the date, not by adding 24 hours: when the clocks
    change, a day has 23 or 25. Raises ValueError for a date too close to year 1 or 9999 to
    have limits. It doesn't check that date_from is before date_to: the tools do (AC-3.9).
    """
    try:
        start = None if date_from is None else _midnight_utc(date_from, zone)
        before = None if date_to is None else _midnight_utc(date_to + timedelta(days=1), zone)
    except OverflowError as error:
        raise ValueError("date out of range") from error
    return start, before
