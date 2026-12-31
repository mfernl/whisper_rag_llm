"""Spec 007 R3: find_recordings(), the fixed queries of the agent over a user's recordings (plan
section 4.4). The rows are inserted directly with fixed dates and durations, so every total and
every order is known.
"""
import json
from datetime import timedelta

import pytest

from app.recordings import (MAX_RECORDINGS, Recording, _state, find_recordings,
                            get_recordings)
from tests.test_transcriptions import add_batch, add_session, utc

MICROSECOND = timedelta(microseconds=1)


def ids(found):
    """Supports spec 007 R3: the ids of the listed recordings, in their order."""
    return [recording.id for recording in found.recordings]


class TestState:
    @pytest.mark.parametrize("type, closed_at, ingestion_status, expected", [
        ("batch", None, "done", "searchable"),
        ("batch", None, "pending", "pending"),
        ("batch", None, "failed", "failed"),
        ("session", None, "pending", "open"),
        ("session", utc(10), "done", "searchable"),
        ("session", utc(10), "pending", "pending"),
        ("session", utc(10), "failed", "failed"),
    ])
    def test_state(self, type, closed_at, ingestion_status, expected):
        """Spec 007 AC-3.3: only a recording with its ingestion done can be searched. Only a
        session can be open: a batch never has a closing date."""
        assert _state(type, closed_at, ingestion_status) == expected


class TestTotals:
    def test_batches_and_sessions_count_together(self, db_session, user):
        """Spec 007 AC-3.2: the totals add both kinds. A session with two requests is one
        recording, as long as the two together."""
        add_batch(db_session, user.username, "B1", utc(10), duration_ms=60_000)
        add_session(db_session, user.username, "S1", utc(11), request_durations_ms=(10_000, 20_000))

        found = find_recordings(db_session, username=user.username)

        assert (found.total, found.total_duration_ms) == (2, 90_000)

    def test_the_totals_can_be_written_as_json(self, db_session, user):
        """Spec 007 AC-3.2: the LLM reads the totals as JSON, so they are plain numbers, not the
        Decimal that PostgreSQL's SUM gives."""
        add_batch(db_session, user.username, "B1", utc(10), duration_ms=60_000)

        found = find_recordings(db_session, username=user.username)

        assert json.dumps([found.total, found.total_duration_ms]) == "[1, 60000]"

    def test_nothing_found_is_zero(self, db_session, user):
        """Spec 007 AC-3.2: with no recordings the totals are 0 and 0, not None: "you uploaded
        nothing" is an answer too."""
        found = find_recordings(db_session, username=user.username)

        assert (found.total, found.total_duration_ms, found.recordings) == (0, 0, [])

    def test_a_session_without_requests_counts(self, db_session, user):
        """Spec 007 AC-3.2: a session that has just been opened has no audio yet, but it is a
        recording, with duration 0."""
        add_session(db_session, user.username, "S1", utc(11))

        found = find_recordings(db_session, username=user.username)

        assert (found.total, found.total_duration_ms) == (1, 0)
        assert found.recordings[0].duration_ms == 0

    def test_the_list_is_cut_but_not_the_totals(self, db_session, user):
        """Spec 007 AC-3.2: 21 recordings give a total of 21 and the duration of the 21, but only
        20 rows. The longest one is stored last and still comes first: the order goes before the
        cut."""
        for number in range(1, 22):
            add_batch(db_session, user.username, f"B{number}", utc(number),
                      duration_ms=number * 1000)

        found = find_recordings(db_session, username=user.username, order="longest")

        assert (found.total, found.total_duration_ms) == (21, 231_000)
        assert len(found.recordings) == MAX_RECORDINGS == 20
        assert ids(found)[0] == "B21"
        assert "B1" not in ids(found)   # the shortest one is the one left out


class TestOwner:
    @pytest.fixture(autouse=True)
    def two_users(self, db_session, user, other_user):
        """Supports spec 007 AC-5.2: articuno and zapdos have a batch and a session each."""
        for owner in (user.username, other_user.username):
            add_batch(db_session, owner, f"{owner}#B", utc(10), duration_ms=1000)
            add_session(db_session, owner, f"{owner}#S", utc(11), request_durations_ms=(2000,))

    def test_a_user_only_finds_their_own(self, db_session, user):
        """Spec 007 AC-5.2: nothing of zapdos is in the list or in the totals, neither the batch
        nor the session."""
        found = find_recordings(db_session, username=user.username)

        assert ids(found) == ["articuno#S", "articuno#B"]
        assert (found.total, found.total_duration_ms) == (2, 3000)

    def test_an_admin_finds_everybodys(self, db_session):
        """Spec 007 AC-5.2: username=None finds the recordings of both users, each one with its
        owner."""
        found = find_recordings(db_session, username=None)

        assert (found.total, found.total_duration_ms) == (4, 6000)
        assert {r.id: r.owner for r in found.recordings} == {
            "articuno#B": "articuno", "articuno#S": "articuno",
            "zapdos#B": "zapdos", "zapdos#S": "zapdos"}

    def test_the_owner_filter_stays_with_the_others(self, db_session, user):
        """Spec 007 AC-5.2: with a date and a type, the recordings of zapdos stay out."""
        found = find_recordings(db_session, username=user.username, start=utc(9), before=utc(12),
                                type="batch")

        assert (ids(found), found.total) == (["articuno#B"], 1)


class TestFilters:
    @pytest.mark.parametrize("kind", ["batch", "session"])
    def test_the_limits_of_the_day(self, db_session, user, kind):
        """Spec 007 AC-3.5, AC-3.7: the first instant is inside and `before` is outside. A batch
        counts by its upload, and a session by its start: these are closed days later."""
        start, before = utc(10, 0), utc(11, 0)
        for name, moment in [("too early", start - MICROSECOND), ("first", start),
                             ("last", before - MICROSECOND), ("too late", before)]:
            if kind == "batch":
                add_batch(db_session, user.username, name, moment)
            else:
                add_session(db_session, user.username, name, moment, closed_at=utc(20),
                            request_durations_ms=(1000,))

        found = find_recordings(db_session, username=user.username, start=start, before=before)

        assert ids(found) == ["last", "first"]
        assert (found.total, found.total_duration_ms) == (2, 2000)

    @pytest.mark.parametrize("filters, expected", [
        ({"start": utc(11)}, ["day 12", "day 11"]),
        ({"before": utc(11)}, ["day 10"]),
    ])
    def test_only_one_limit(self, db_session, user, filters, expected):
        """Spec 007 AC-3.1: each limit also works alone, for "since Monday" or "before
        Christmas"."""
        for day in (10, 11, 12):
            add_batch(db_session, user.username, f"day {day}", utc(day))

        found = find_recordings(db_session, username=user.username, **filters)

        assert (ids(found), found.total) == (expected, len(expected))

    @pytest.mark.parametrize("type, expected", [("batch", ["B1"]), ("session", ["S1"])])
    def test_by_type(self, db_session, user, type, expected):
        """Spec 007 AC-3.1: only the uploads, or only the sessions."""
        add_batch(db_session, user.username, "B1", utc(10))
        add_session(db_session, user.username, "S1", utc(11))

        found = find_recordings(db_session, username=user.username, type=type)

        assert (ids(found), found.total) == (expected, 1)


class TestRows:
    def test_the_fields_of_a_batch_and_a_session(self, db_session, user):
        """Spec 007 AC-3.2, AC-3.3, AC-3.5: each kind fills the same fields from its own table."""
        add_batch(db_session, user.username, "B1", utc(10), duration_ms=5000, status="failed")
        add_session(db_session, user.username, "S1", utc(11), closed_at=utc(12), status="done",
                    request_durations_ms=(2000, 3500))
        add_session(db_session, user.username, "S2", utc(13), request_durations_ms=(1000,))

        found = find_recordings(db_session, username=user.username)

        assert found.recordings == [
            Recording(type="session", id="S2", owner="articuno", date=utc(13), duration_ms=1000,
                      state="open"),
            Recording(type="session", id="S1", owner="articuno", date=utc(11), duration_ms=5500,
                      state="searchable"),
            Recording(type="batch", id="B1", owner="articuno", date=utc(10), duration_ms=5000,
                      state="failed"),
        ]

    @pytest.mark.parametrize("order, expected", [
        ("newest", ["B2", "S1", "B1"]),
        ("oldest", ["B1", "S1", "B2"]),
        ("longest", ["S1", "B1", "B2"]),
        ("shortest", ["B2", "B1", "S1"]),
    ])
    def test_each_order(self, db_session, user, order, expected):
        """Spec 007 AC-3.1: the four orders mix batches and sessions in one list."""
        add_batch(db_session, user.username, "B1", utc(10), duration_ms=4000)
        add_session(db_session, user.username, "S1", utc(11), request_durations_ms=(3000, 3000))
        add_batch(db_session, user.username, "B2", utc(12), duration_ms=1000)

        found = find_recordings(db_session, username=user.username, order=order)

        assert ids(found) == expected

    def test_newest_is_the_default(self, db_session, user):
        """Spec 007 AC-3.1: without an order, the newest recording comes first."""
        add_batch(db_session, user.username, "old", utc(10))
        add_batch(db_session, user.username, "new", utc(12))

        assert ids(find_recordings(db_session, username=user.username)) == ["new", "old"]

    @pytest.mark.parametrize("order", ["newest", "oldest", "longest", "shortest"])
    def test_ties_always_have_the_same_order(self, db_session, user, order):
        """Spec 007 AC-3.1 (plan section 4.4): with the same date and the same duration, the id
        decides, from a to z. The rows are stored in another order."""
        add_session(db_session, user.username, "c", utc(10), request_durations_ms=(1000,))
        for name in ("d", "a", "b"):
            add_batch(db_session, user.username, name, utc(10), duration_ms=1000)

        assert ids(find_recordings(db_session, username=user.username, order=order)) == [
            "a", "b", "c", "d"]


class TestGetRecordings:

    def test_only_the_ones_asked_for(self, db_session, user):
        """Spec 007 AC-6.1: by type and id, with the same values as in find_recordings(). A batch
        and a session with the same id are two recordings."""
        add_batch(db_session, user.username, "same", utc(10), duration_ms=5000)
        add_session(db_session, user.username, "same", utc(11), closed_at=utc(12), status="done",
                    request_durations_ms=(2000, 3500))
        add_batch(db_session, user.username, "other", utc(13))

        found = get_recordings(db_session, {("session", "same")}, username=user.username)

        assert found == {("session", "same"): Recording(
            type="session", id="same", owner="articuno", date=utc(11), duration_ms=5500,
            state="searchable")}

    def test_never_another_users(self, db_session, user, other_user):
        """Spec 007 AC-5.2: the owner filter is here too, although the ids come from a search that
        already had it."""
        add_batch(db_session, other_user.username, "zapdos#B", utc(10))

        assert get_recordings(db_session, {("batch", "zapdos#B")}, username=user.username) == {}
        assert len(get_recordings(db_session, {("batch", "zapdos#B")}, username=None)) == 1

    def test_nothing_asked_no_query(self):
        """Supports spec 007 R2: a search that found nothing doesn't ask for its recordings. No
        database here: a query would fail the test."""
        assert get_recordings(None, set(), username="articuno") == {}
