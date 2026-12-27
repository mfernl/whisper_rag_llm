"""Spec 005 R4: limits on what a user can send (plan section 3).

T10: the size limits. The file part of a multipart form is already spooled by Starlette
(at most 1 MB in memory, the rest on disk) when the endpoint runs, so its size is known
before the endpoint reads a byte (plan section 3.1).

T11: the daily audio quota, computed from the stored rows (plan section 3.2). The
functions take `now`, so the tests pick the day with a fixed clock (plan section 4).

Spec 006 T9: the daily limit of questions, counted from the ask_log rows (AC-6.6). The limit
through /ask is tested in test_ask.py.
"""
import io
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException, UploadFile

import app.main as main
from app.limits import (DAILY_AUDIO_LIMIT_MS, DAILY_QUESTION_LIMIT, MAX_BROADCAST_BYTES,
                        MAX_UPLOAD_BYTES, MINUTE_MS, audio_used_today, check_question_quota,
                        check_quota, check_size, questions_asked_today)
from app.models import (AskLog, BatchTranscription, RealTimeSession, RealTimeTranscription,
                        time_now)
from tests.helpers import create_rt_session, silent_wav


@pytest.fixture
def no_transcription(monkeypatch):
    """Supports spec 005 AC-4.1: Whisper must not run for a rejected file."""
    async def must_not_transcribe(*args, **kwargs):
        pytest.fail("the endpoint transcribed a file it should have rejected")

    monkeypatch.setattr(main, "generar_transcripcion", must_not_transcribe)


def oversized(limit):
    """Supports spec 005 AC-4.1: the "uploaded_file" field with limit + 1 bytes. Not real
    audio: if the endpoint tried to decode it, it would answer 500, not 413, so a 413
    also shows the check runs before decoding."""
    return {"uploaded_file": ("big.wav", b"\x00" * (limit + 1), "audio/wav")}


class TestCheckSize:

    def test_at_the_limit_passes(self):
        """Spec 005 AC-4.1: a file of exactly the limit is allowed (the limit is the
        largest size accepted, not the first one rejected)."""
        check_size(UploadFile(io.BytesIO(), size=MAX_UPLOAD_BYTES), MAX_UPLOAD_BYTES)

    def test_one_byte_over_is_413(self):
        """Spec 005 AC-4.1: one byte over the limit gives 413, with the limit in MB in
        the message."""
        with pytest.raises(HTTPException) as error:
            check_size(UploadFile(io.BytesIO(), size=MAX_UPLOAD_BYTES + 1), MAX_UPLOAD_BYTES)

        assert error.value.status_code == 413
        assert "30 MB" in error.value.detail

    def test_unknown_size_is_413(self):
        """Spec 005 AC-4.1 (plan section 3.1): UploadFile.size can be None; an unknown
        size is rejected, the safe side."""
        with pytest.raises(HTTPException) as error:
            check_size(UploadFile(io.BytesIO(), size=None), MAX_UPLOAD_BYTES)

        assert error.value.status_code == 413


def test_upload_over_30_mb_rejected(api_client, db_session, user_headers, no_transcription):
    """Spec 005 AC-4.1: /upload with more than 30 MB (10^6 bytes each, plan P4) answers
    413, stores no batch, and neither decodes nor transcribes the file."""
    response = api_client.put("/upload", headers=user_headers, files=oversized(MAX_UPLOAD_BYTES),
                              params={"iWordDetection": False})

    assert response.status_code == 413
    assert db_session.query(BatchTranscription).count() == 0


def test_broadcast_over_2_mb_rejected(api_client, db_session, user_headers, no_transcription):
    """Spec 005 AC-4.1: /broadcast with more than 2 MB answers 413 and stores nothing;
    the session stays open."""
    session_id = create_rt_session(api_client, user_headers)

    response = api_client.put("/broadcast", headers=user_headers,
                              files=oversized(MAX_BROADCAST_BYTES),
                              params={"RTsession_id": session_id, "iWordDetection": False})

    assert response.status_code == 413
    assert db_session.query(RealTimeTranscription).count() == 0


def test_normal_upload_has_its_size(api_client, user_headers, monkeypatch):
    """Spec 005 AC-4.1 (plan section 3.1): a normal multipart upload reaches the endpoint
    with UploadFile.size set (if it were None, every upload would get 413). Checked on
    /broadcast with a small real WAV and a fake transcription: 200."""
    async def transcribe(*args, **kwargs):
        return [{"start": "0.00", "end": "0.10", "text": "hola"}]

    monkeypatch.setattr(main, "generar_transcripcion", transcribe)
    session_id = create_rt_session(api_client, user_headers)

    response = api_client.put("/broadcast", headers=user_headers, files=silent_wav(),
                              params={"RTsession_id": session_id, "iWordDetection": False})

    assert response.status_code == 200, response.text


@pytest.mark.parametrize("path, limit", [("/upload", "30 MB"), ("/broadcast", "2 MB")])
def test_limits_in_openapi(api_client, path, limit):
    """Spec 005 AC-4.3: the OpenAPI description of /upload and /broadcast states the size
    limit, so a client reading /openapi.json (or the Swagger UI) knows it."""
    schema = api_client.get("/openapi.json").json()

    assert limit in schema["paths"][path]["put"]["description"]


# --- T11: daily audio quota (AC-4.2) ---

NOW = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)   # fixed clock (plan section 4)
START_OF_DAY = datetime(2026, 12, 20, tzinfo=timezone.utc)


def add_batch(db, username, received_at, ms):
    """Supports spec 005 AC-4.2: stores one batch of `ms` milliseconds received at
    `received_at`, as /upload would after transcribing it."""
    db.add(BatchTranscription(batch_id=f"{username}#{uuid.uuid4()}", username=username,
                              received_at=received_at, audio_duration_ms=ms, segments=[]))
    db.commit()


def add_rt_request(db, username, received_at, ms):
    """Supports spec 005 AC-4.2: stores one real-time request of `ms` milliseconds in a
    new session of `username`, as /broadcast would. The request has no username: the
    quota finds it through rt_session."""
    session_id = f"{username}#{uuid.uuid4()}"
    db.add(RealTimeSession(session_id=session_id, username=username))
    db.add(RealTimeTranscription(session_id=session_id, received_at=received_at,
                                 audio_duration_ms=ms, segments=[]))
    db.commit()


class TestAudioUsedToday:

    def test_nothing_stored_is_zero(self, db_session, user):
        """Spec 005 AC-4.2: a user with no audio today has used 0 ms (0, not None: SUM
        over no rows is NULL in SQL)."""
        assert audio_used_today(db_session, user.username, NOW) == 0

    def test_batch_and_realtime_add_up(self, db_session, user):
        """Spec 005 AC-4.2: batch and real-time audio count together, including two
        requests of one session."""
        add_batch(db_session, user.username, NOW - timedelta(hours=1), 10 * MINUTE_MS)
        add_rt_request(db_session, user.username, NOW - timedelta(minutes=30), 5 * MINUTE_MS)
        add_rt_request(db_session, user.username, START_OF_DAY, 2 * MINUTE_MS)

        assert audio_used_today(db_session, user.username, NOW) == 17 * MINUTE_MS

    def test_yesterday_does_not_count(self, db_session, user):
        """Spec 005 AC-4.2: the quota is per UTC calendar day; audio received one
        microsecond before midnight belongs to yesterday."""
        just_before = START_OF_DAY - timedelta(microseconds=1)
        add_batch(db_session, user.username, just_before, 50 * MINUTE_MS)
        add_rt_request(db_session, user.username, just_before, 50 * MINUTE_MS)
        add_batch(db_session, user.username, START_OF_DAY, 1 * MINUTE_MS)

        assert audio_used_today(db_session, user.username, NOW) == 1 * MINUTE_MS

    def test_day_is_utc_whatever_the_zone_of_now(self, db_session, user):
        """Spec 005 AC-4.2: 00:30 in Madrid (UTC+1) is still 23:30 of the previous UTC
        day, so audio from that UTC day counts."""
        madrid_now = datetime(2026, 12, 21, 0, 30, tzinfo=timezone(timedelta(hours=1)))
        add_batch(db_session, user.username, datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
                  3 * MINUTE_MS)

        assert audio_used_today(db_session, user.username, madrid_now) == 3 * MINUTE_MS

    def test_other_user_does_not_count(self, db_session, user, other_user):
        """Spec 005 AC-4.2: the quota is per user; another user's batch and real-time
        audio don't count."""
        add_batch(db_session, other_user.username, NOW, 30 * MINUTE_MS)
        add_rt_request(db_session, other_user.username, NOW, 30 * MINUTE_MS)

        assert audio_used_today(db_session, user.username, NOW) == 0


class TestCheckQuota:

    def test_exactly_the_limit_passes(self, db_session, user):
        """Spec 005 AC-4.2: a request that lands exactly on 60 minutes is allowed; only
        going over is rejected."""
        add_batch(db_session, user.username, NOW, DAILY_AUDIO_LIMIT_MS - MINUTE_MS)

        check_quota(db_session, user.username, MINUTE_MS, NOW)

    def test_one_ms_over_is_429(self, db_session, user):
        """Spec 005 AC-4.2: one millisecond over the limit gives 429, with the limit in
        the message."""
        add_batch(db_session, user.username, NOW, DAILY_AUDIO_LIMIT_MS - MINUTE_MS)

        with pytest.raises(HTTPException) as error:
            check_quota(db_session, user.username, MINUTE_MS + 1, NOW)

        assert error.value.status_code == 429
        assert "60 minutes" in error.value.detail


def test_upload_over_quota_429(api_client, db_session, user, user_headers, no_transcription):
    """Spec 005 AC-4.2: a user 50 ms below the quota who uploads 100 ms of audio gets
    429; no batch is stored and Whisper is not called (the check runs after decoding,
    before transcribing)."""
    add_batch(db_session, user.username, time_now(), DAILY_AUDIO_LIMIT_MS - 50)

    response = api_client.put("/upload", headers=user_headers, files=silent_wav(100),
                              params={"iWordDetection": False})

    assert response.status_code == 429, response.text
    assert db_session.query(BatchTranscription).count() == 1   # only the seeded one


def test_broadcast_over_quota_429(api_client, db_session, user, user_headers, no_transcription):
    """Spec 005 AC-4.2: batch minutes count against real-time requests too. A user 50 ms
    below the quota (from a batch) who broadcasts 100 ms gets 429; the request is not
    stored and the session stays open. Short amounts: 2 minutes of WAV would be over
    the 2 MB /broadcast limit and get 413 instead."""
    add_batch(db_session, user.username, time_now(), DAILY_AUDIO_LIMIT_MS - 50)
    session_id = create_rt_session(api_client, user_headers)

    response = api_client.put("/broadcast", headers=user_headers, files=silent_wav(100),
                              params={"RTsession_id": session_id, "iWordDetection": False})

    assert response.status_code == 429, response.text
    assert db_session.query(RealTimeTranscription).count() == 0
    session = db_session.query(RealTimeSession).filter_by(session_id=session_id).one()
    assert session.closed_at is None


@pytest.mark.parametrize("path", ["/upload", "/broadcast"])
def test_quota_in_openapi(api_client, path):
    """Spec 005 AC-4.3: the OpenAPI description of /upload and /broadcast states the
    daily audio quota and its status code."""
    description = api_client.get("/openapi.json").json()["paths"][path]["put"]["description"]

    assert "60 minutes" in description
    assert "429" in description


# --- Spec 006 T9: daily limit of questions (AC-6.6) ---

def add_questions(db, username, asked_at, count=1):
    """Supports spec 006 AC-6.6: `count` questions of `username`, as /ask records them."""
    db.add_all([AskLog(username=username, asked_at=asked_at) for _ in range(count)])
    db.commit()


class TestQuestionQuota:

    def test_only_todays_own_questions_count(self, db_session, user, other_user):
        """Spec 006 AC-6.6: the count is per user and UTC calendar day: midnight itself is
        today, a microsecond before is yesterday, and another user's don't count."""
        add_questions(db_session, user.username, START_OF_DAY - timedelta(microseconds=1), 5)
        add_questions(db_session, user.username, START_OF_DAY)
        add_questions(db_session, user.username, NOW)
        add_questions(db_session, other_user.username, NOW, 7)

        assert questions_asked_today(db_session, user.username, NOW) == 2

    def test_the_100th_question_passes_and_the_101st_is_429(self, db_session, user):
        """Spec 006 AC-6.6: with 99 questions asked one more is allowed; with 100 it is 429,
        with the limit in the message."""
        add_questions(db_session, user.username, NOW, DAILY_QUESTION_LIMIT - 1)
        check_question_quota(db_session, user.username, NOW)

        add_questions(db_session, user.username, NOW)
        with pytest.raises(HTTPException) as error:
            check_question_quota(db_session, user.username, NOW)

        assert error.value.status_code == 429
        assert "100 questions" in error.value.detail

    def test_no_text_is_stored(self):
        """Spec 006 AC-6.6, AC-6.5: the table holds who asked and when, and has no column
        where a question or an answer could end up."""
        assert set(AskLog.__table__.columns.keys()) == {"id", "username", "asked_at"}
