"""Spec 007 AC-3.6, AC-3.7: the calendar the LLM gets, and local days as UTC limits (plan
section 5).

Pure functions, so no database, no LLM and no Docker. Every expected UTC time is written by
hand: Madrid is UTC+1 in winter and UTC+2 in summer.
"""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.dates import calendar_for, day_range_utc

MADRID = ZoneInfo("Europe/Madrid")
NEW_YORK = ZoneInfo("America/New_York")


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


class TestCalendarFor:

    def test_today_and_the_14_days_before(self):
        """Spec 007 AC-3.6: today with its weekday, the time zone, and the 14 days before
        with theirs, the most recent first. 27 December 2026 is a Sunday."""
        calendar = calendar_for(utc(2026, 12, 27, 12), MADRID)

        assert calendar["today"] == {"date": "2026-12-27", "weekday": "Sunday"}
        assert calendar["time_zone"] == "Europe/Madrid"
        days = calendar["previous_days"]
        assert len(days) == 14
        assert days[0] == {"date": "2026-12-26", "weekday": "Saturday"}
        assert days[4] == {"date": "2026-12-22", "weekday": "Tuesday"}
        assert days[-1] == {"date": "2026-12-13", "weekday": "Sunday"}

    def test_today_depends_on_the_time_zone(self):
        """Spec 007 AC-3.6: at 23:30 UTC on Tuesday it is already Wednesday in Madrid and
        still Tuesday in New York, so "today" must come from the question's time zone."""
        now = utc(2026, 12, 15, 23, 30)

        assert calendar_for(now, MADRID)["today"] == {"date": "2026-12-16",
                                                      "weekday": "Wednesday"}
        assert calendar_for(now, NEW_YORK)["today"] == {"date": "2026-12-15",
                                                        "weekday": "Tuesday"}

    def test_previous_days_across_a_clock_change(self):
        """Spec 007 AC-3.6: just after midnight on the day after the clocks change (29 March
        2026, a 23-hour day), no day is skipped or repeated. Subtracting 24 hours from the
        time, instead of a day from the date, would skip the 29th."""
        calendar = calendar_for(utc(2026, 3, 29, 22, 30), MADRID)   # 00:30 on the 30th

        assert calendar["today"]["date"] == "2026-03-30"
        assert [day["date"] for day in calendar["previous_days"][:3]] == [
            "2026-03-29", "2026-03-28", "2026-03-27"]


class TestDayRangeUtc:

    @pytest.mark.parametrize("day, start, before, hours", [
        (date(2026, 12, 15), utc(2026, 12, 14, 23), utc(2026, 12, 15, 23), 24),
        (date(2026, 7, 15), utc(2026, 7, 14, 22), utc(2026, 7, 15, 22), 24),
        (date(2026, 3, 29), utc(2026, 3, 28, 23), utc(2026, 3, 29, 22), 23),
        (date(2026, 10, 25), utc(2026, 10, 24, 22), utc(2026, 10, 25, 23), 25),
    ], ids=["winter", "summer", "23-hour day", "25-hour day"])
    def test_one_day_in_madrid(self, day, start, before, hours):
        """Spec 007 AC-3.7: one local day goes from its midnight up to the next midnight, also
        when the clocks change and the day has 23 or 25 hours."""
        limits = day_range_utc(day, day, MADRID)

        assert limits == (start, before)
        assert limits[1] - limits[0] == timedelta(hours=hours)

    def test_several_days_include_the_last_one(self):
        """Spec 007 AC-3.7: `date_to` is included whole: the limit is the midnight after it."""
        assert day_range_utc(date(2026, 12, 14), date(2026, 12, 20), MADRID) == (
            utc(2026, 12, 13, 23), utc(2026, 12, 20, 23))

    def test_just_after_local_midnight_is_the_local_day(self):
        """Spec 007 AC-3.7: 00:30 on the 15th in Madrid is 23:30 of the 14th in UTC, and it
        belongs to the 15th."""
        moment = datetime(2026, 12, 15, 0, 30, tzinfo=MADRID)

        start, before = day_range_utc(date(2026, 12, 15), date(2026, 12, 15), MADRID)
        assert start <= moment < before
        start, before = day_range_utc(date(2026, 12, 14), date(2026, 12, 14), MADRID)
        assert not start <= moment < before

    def test_a_missing_date_leaves_that_side_open(self):
        """Spec 007 AC-3.7: both dates are optional in the tools (AC-2.1, AC-3.1)."""
        day = date(2026, 12, 15)

        assert day_range_utc(day, None, MADRID) == (utc(2026, 12, 14, 23), None)
        assert day_range_utc(None, day, MADRID) == (None, utc(2026, 12, 15, 23))
        assert day_range_utc(None, None, MADRID) == (None, None)

    def test_the_limits_are_in_utc(self):
        """Spec 007 AC-3.7: the comparisons above hold for equal instants in any time zone,
        so this checks that the limits really come out in UTC."""
        limits = day_range_utc(date(2026, 12, 15), date(2026, 12, 15), MADRID)

        assert [limit.tzinfo for limit in limits] == [timezone.utc, timezone.utc]

    def test_a_day_without_midnight(self):
        """Spec 007 AC-3.7: in Chile the clocks jump from 00:00 to 01:00 on 6 September 2026,
        so that day has no midnight. It starts at the jump, 04:00 UTC, and the day before
        ends there: no gap and no overlap between them."""
        chile = ZoneInfo("America/Santiago")

        assert day_range_utc(date(2026, 9, 6), None, chile)[0] == utc(2026, 9, 6, 4)
        assert day_range_utc(None, date(2026, 9, 5), chile)[1] == utc(2026, 9, 6, 4)

    @pytest.mark.parametrize("date_from, date_to, zone", [
        (None, date.max, MADRID),                   # 9999-12-31 has no day after it
        (date.min, None, ZoneInfo("Asia/Tokyo")),   # year 1 there is still year 0 in UTC
    ], ids=["last date", "first date"])
    def test_a_date_that_does_not_fit_is_a_value_error(self, date_from, date_to, zone):
        """Supports spec 007 AC-3.9: Pydantic accepts these dates, but Python can't calculate
        their limits. A ValueError lets the tool answer the LLM with an error message; the
        OverflowError that Python raises would end the request with a 500."""
        with pytest.raises(ValueError):
            day_range_utc(date_from, date_to, zone)
