"""Spec 006 R8: GET /transcriptions lists the asker's sources (plan section 7).

A source is a batch (one /upload) or a real-time session. A citation in /ask names a
source id; this endpoint is how a user finds out which ids are theirs. The rows are
inserted directly with fixed dates, so the expected order is known.
"""
from datetime import datetime, timezone

import pytest

from app.auth import create_access_token
from app.models import BatchTranscription, RealTimeSession, RealTimeTranscription
from tests.helpers import bearer


def utc(day, hour=12):
    """Supports spec 006 AC-8.1: a fixed UTC date-time in December 2026."""
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)


def add_batch(db_session, username, batch_id, received_at, duration_ms=1000, status="done"):
    """Supports spec 006 AC-8.1: one stored /upload."""
    db_session.add(BatchTranscription(batch_id=batch_id, username=username,
                                      received_at=received_at, audio_duration_ms=duration_ms,
                                      ingestion_status=status, segments=[]))


def add_session(db_session, username, session_id, created_at, closed_at=None,
                request_durations_ms=(), status="pending"):
    """Supports spec 006 AC-8.1: one real-time session with one row per /broadcast."""
    db_session.add(RealTimeSession(session_id=session_id, username=username,
                                   created_at=created_at, closed_at=closed_at,
                                   ingestion_status=status))
    db_session.flush()   # the session row first: the requests' foreign key points to it
    for i, duration in enumerate(request_durations_ms):
        db_session.add(RealTimeTranscription(session_id=session_id,
                                             received_at=created_at.replace(minute=i),
                                             audio_duration_ms=duration, segments=[]))


@pytest.fixture
def two_users_sources(db_session, user, other_user):
    """Supports spec 006 AC-8.1: articuno has two batches and two sessions on different
    days; zapdos has one batch, which articuno must never see."""
    add_batch(db_session, user.username, "articuno#B1", utc(10), duration_ms=5000)
    add_session(db_session, user.username, "articuno#S1", utc(11), closed_at=utc(11, 13),
                request_durations_ms=(2000, 3000), status="done")
    add_batch(db_session, user.username, "articuno#B2", utc(13), duration_ms=7000,
              status="failed")
    add_session(db_session, user.username, "articuno#S2", utc(14))   # open, no requests yet
    add_batch(db_session, other_user.username, "zapdos#B1", utc(12))
    db_session.commit()


class TestListTranscriptions:

    def test_user_sees_only_own_sources_newest_first(self, two_users_sources, api_client,
                                                     user_headers):
        """Spec 006 AC-8.1: a user gets their own batches and sessions, newest first, and
        nothing of another user's."""
        response = api_client.get("/transcriptions", headers=user_headers)

        assert response.status_code == 200
        ids = [source["id"] for source in response.json()]
        assert ids == ["articuno#S2", "articuno#B2", "articuno#S1", "articuno#B1"]

    def test_fields_of_a_batch_and_a_session(self, two_users_sources, api_client,
                                             user_headers):
        """Spec 006 AC-8.1: each source has its type, id, date-time, duration, close
        date-time (sessions only) and ingestion status; a session's duration is the sum of
        its requests; a user's list has no username field."""
        sources = {s["id"]: s for s in api_client.get("/transcriptions",
                                                      headers=user_headers).json()}

        assert sources["articuno#B2"] == {
            "type": "batch", "id": "articuno#B2", "created_at": "2026-12-13T12:00:00Z",
            "duration_ms": 7000, "closed_at": None, "ingestion_status": "failed"}
        assert sources["articuno#S1"] == {
            "type": "session", "id": "articuno#S1", "created_at": "2026-12-11T12:00:00Z",
            "duration_ms": 5000, "closed_at": "2026-12-11T13:00:00Z",
            "ingestion_status": "done"}

    def test_open_session_without_requests(self, two_users_sources, api_client,
                                           user_headers):
        """Spec 006 AC-8.1: an open session with no /broadcast yet is listed with duration 0
        and no close date-time (the outer join keeps it)."""
        sources = {s["id"]: s for s in api_client.get("/transcriptions",
                                                      headers=user_headers).json()}

        assert sources["articuno#S2"]["duration_ms"] == 0
        assert sources["articuno#S2"]["closed_at"] is None
        assert sources["articuno#S2"]["ingestion_status"] == "pending"

    def test_user_without_sources_gets_empty_list(self, user, api_client, user_headers):
        """Spec 006 AC-8.1: a user who has uploaded nothing gets an empty list, not an
        error."""
        response = api_client.get("/transcriptions", headers=user_headers)

        assert response.status_code == 200
        assert response.json() == []

    def test_admin_sees_every_user_with_owner(self, two_users_sources, admin, api_client):
        """Spec 006 AC-8.1 (Q13): an admin gets every user's sources, each with its
        username."""
        response = api_client.get("/transcriptions",
                                  headers=bearer(create_access_token(admin.username)))

        assert response.status_code == 200
        owners = {s["id"]: s["username"] for s in response.json()}
        assert owners == {"articuno#B1": "articuno", "articuno#S1": "articuno",
                          "articuno#B2": "articuno", "articuno#S2": "articuno",
                          "zapdos#B1": "zapdos"}

    def test_without_token_is_401(self, api_client):
        """Spec 006 AC-8.1: the list needs a logged-in user (401 without a token, as every
        protected endpoint, spec 003 AC-1.4)."""
        response = api_client.get("/transcriptions")

        assert response.status_code == 401
