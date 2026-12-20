"""Spec 005 R2: real-time sessions kept in the database (T6, plan section 4.2, ADR 0002),
and their expiry: the deadline, expired-on-request and the sweeper (T7, plan sections 4.1,
4.3), and their ingestion when they close (T8). Tests whose session gets closed use
ingesting_client: closing ingests, which needs the app's embedder and SessionLocal on the
test database.

Whisper is faked (fake_transcription): these tests check what is stored and when, not
what Whisper hears; test_fastapi.py has the real-model session flow (spec 004 AC-4.3).
"""
import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

import app.main as main
from app.auth import create_access_token
from app.models import RealTimeSession, RealTimeTranscription, time_now
from app.sessions import (RTSESSION_EXP, close_expired_sessions, close_session,
                          session_deadline, sweep_forever)
from tests.helpers import bearer, chunk_rows, close_rt_session, create_rt_session, silent_wav


@pytest.fixture
def fake_transcription(monkeypatch):
    """Supports spec 005 R2: replaces Whisper. Each call "hears" the next word of
    `words`, as one segment in Whisper's format (times as strings). Returns the list, so a
    test can read or change what comes next. Patched in main, where /broadcast looks the
    name up."""
    words = ["uno", "dos", "tres", "cuatro"]
    calls = []

    async def transcribe(nombre, input_dir):
        word = words[len(calls)]
        calls.append(word)
        return [{"start": "0.00", "end": "1.50", "text": word}]

    monkeypatch.setattr(main, "generar_transcripcion", transcribe)
    return calls


def broadcast(client, user_headers, session_id, ms=100):
    """Supports spec 005 R2: sends one chunk of `ms` ms of silence to the session."""
    return client.put("/broadcast", headers=user_headers, files=silent_wav(ms),
                      params={"RTsession_id": session_id, "iWordDetection": False})


def stored_requests(db_session, session_id):
    """Supports spec 005 R2: the session's realtime_transcription rows, in received order."""
    return (db_session.query(RealTimeTranscription).filter_by(session_id=session_id)
            .order_by(RealTimeTranscription.received_at, RealTimeTranscription.id).all())


def test_create_stores_session(api_client, db_session, user, user_headers):
    """Spec 005 AC-2.1: /crearRTsession stores an rt_session row with the session_id,
    the user's username and the creation date-time in UTC; the session starts open and
    with its ingestion pending."""
    before = datetime.now(timezone.utc)
    session_id = create_rt_session(api_client, user_headers)
    after = datetime.now(timezone.utc)

    row = db_session.query(RealTimeSession).filter_by(session_id=session_id).one()
    assert row.username == user.username
    assert before <= row.created_at <= after   # aware: comparing with naive would raise
    assert row.closed_at is None
    assert row.ingestion_status == "pending"


def test_broadcast_stores_one_row_per_request(api_client, db_session, user_headers, fake_transcription):
    """Spec 005 AC-2.2: each /broadcast stores one realtime_transcription row linked to
    the session, with the received date-time (UTC), the audio duration in ms and the
    segments with numeric times, before answering."""
    session_id = create_rt_session(api_client, user_headers)
    before = datetime.now(timezone.utc)

    assert broadcast(api_client, user_headers, session_id, ms=100).status_code == 200
    assert broadcast(api_client, user_headers, session_id, ms=250).status_code == 200

    rows = stored_requests(db_session, session_id)
    assert [r.audio_duration_ms for r in rows] == [100, 250]
    assert [r.segments for r in rows] == [
        [{"start": 0.0, "end": 1.5, "text": "uno"}],
        [{"start": 0.0, "end": 1.5, "text": "dos"}],
    ]
    assert all(r.received_at >= before for r in rows)


def test_close_returns_texts_in_order_and_sets_closed_at(ingesting_client, db_session, user_headers,
                                                         fake_transcription):
    """Spec 005 AC-2.3: /cerrarRTsession records the close date-time and returns the
    text built from the stored rows, in received order."""
    session_id = create_rt_session(ingesting_client, user_headers)
    for _ in range(3):
        assert broadcast(ingesting_client, user_headers, session_id).status_code == 200

    response = close_rt_session(ingesting_client, user_headers, session_id)

    assert response.status_code == 200
    assert response.json() == {"session_id": session_id, "full_transcription": "uno dos tres"}
    row = db_session.query(RealTimeSession).filter_by(session_id=session_id).one()
    assert row.closed_at is not None


def test_owner_and_404_read_from_database(ingesting_client, db_session, user, user_headers,
                                          other_user):
    """Spec 005 AC-2.4: the owner check reads rt_session, not memory. A row inserted
    straight into the database (never seen by the API) can be closed by its owner and
    gets 403 for another user; an unknown id gets 404."""
    db_session.add(RealTimeSession(session_id="7#articuno", username=user.username))
    db_session.commit()
    zapdos = bearer(create_access_token(other_user.username))

    assert close_rt_session(ingesting_client, zapdos, "7#articuno").status_code == 403
    assert close_rt_session(ingesting_client, user_headers, "0#nobody").status_code == 404
    assert close_rt_session(ingesting_client, user_headers, "7#articuno").status_code == 200


def test_broadcast_on_closed_session_rejected(ingesting_client, db_session, user_headers,
                                              fake_transcription):
    """Spec 005 AC-2.5: /broadcast on a closed session answers 409 and stores nothing;
    the check runs before Whisper, so nothing is transcribed either."""
    session_id = create_rt_session(ingesting_client, user_headers)
    assert close_rt_session(ingesting_client, user_headers, session_id).status_code == 200

    response = broadcast(ingesting_client, user_headers, session_id)

    assert response.status_code == 409
    assert response.json() == {"detail": "The session is closed"}
    assert stored_requests(db_session, session_id) == []
    assert fake_transcription == []


def test_close_twice_rejected(ingesting_client, db_session, user_headers):
    """Spec 005 plan section 4.2: closing a closed session answers 409 (same rule as
    /broadcast) and keeps the first close time."""
    session_id = create_rt_session(ingesting_client, user_headers)
    assert close_rt_session(ingesting_client, user_headers, session_id).status_code == 200
    first = db_session.query(RealTimeSession).filter_by(session_id=session_id).one().closed_at

    response = close_rt_session(ingesting_client, user_headers, session_id)

    assert response.status_code == 409
    db_session.expire_all()
    assert db_session.query(RealTimeSession).filter_by(session_id=session_id).one().closed_at == first


def test_closed_during_transcription_stores_nothing(api_client, db_session, user_headers, monkeypatch):
    """Spec 005 AC-2.5 and plan section 4.2: if the session is closed while Whisper runs
    (by the owner or by T7's sweeper), the second check finds it closed: 409, nothing
    stored. The fake transcription closes the session itself, through the request's
    database session (the test's db_session)."""
    session_id = create_rt_session(api_client, user_headers)

    async def closes_meanwhile(nombre, input_dir):
        db_session.execute(update(RealTimeSession)
                           .where(RealTimeSession.session_id == session_id)
                           .values(closed_at=time_now()))
        return [{"start": "0.00", "end": "1.50", "text": "tarde"}]

    monkeypatch.setattr(main, "generar_transcripcion", closes_meanwhile)

    response = broadcast(api_client, user_headers, session_id)

    assert response.status_code == 409
    assert stored_requests(db_session, session_id) == []


def test_close_session_is_idempotent(db_session, rt):
    """Spec 005 plan section 4.3: close_session() closes an open session once; a second
    call (e.g. the sweeper racing a request) changes nothing and says so."""
    first_time = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    later = datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc)

    assert close_session(db_session, rt, first_time) is True
    assert close_session(db_session, rt, later) is False
    assert rt.closed_at == first_time


@pytest.fixture
def restartable_app(api_client, fake_embedder, ingestion_on_test_db, monkeypatch):
    """Supports spec 005 AC-2.8: lets a test start the app several times (TestClient with
    "with" runs lifespan, like a new process) on the test database. Whisper is a stand-in
    object (the tests fake the transcription), MiniLM is the fake, and lifespan's own
    SessionLocal() works on db_session's connection. api_client provides the get_db
    override."""
    monkeypatch.setattr(main, "load_whisper_model", lambda: object())
    monkeypatch.setattr(main, "IWORDS_CACHE", [])   # lifespan's load_iwords() replaces it
    # The sweeper would share db_session's connection with the requests, from another
    # thread: off here. test_sweeper_first_pass_runs_at_startup turns it back on.
    monkeypatch.setattr(main, "sweep_once", lambda embedder: [])
    return main.app


def test_session_survives_restart(restartable_app, db_session, user_headers, fake_transcription):
    """Spec 005 AC-2.8: a session created before a restart, and the request stored before
    it, are still usable after it: /broadcast stores, /cerrarRTsession returns both
    texts."""
    with TestClient(restartable_app) as before_restart:
        session_id = create_rt_session(before_restart, user_headers)
        assert broadcast(before_restart, user_headers, session_id).status_code == 200

    with TestClient(restartable_app) as after_restart:
        assert broadcast(after_restart, user_headers, session_id).status_code == 200
        response = close_rt_session(after_restart, user_headers, session_id)

    assert response.status_code == 200
    assert response.json()["full_transcription"] == "uno dos"


EXP = timedelta(seconds=RTSESSION_EXP)
# Read at import, before restartable_app and transcribing_client replace it with a no-op.
REAL_SWEEP_ONCE = main.sweep_once
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)   # fixed clock (plan section 4.1)


def add_session(db_session, username, session_id, created_at, closed_at=None):
    """Supports spec 005 T7: an rt_session row with chosen dates, written straight to the
    database (the API always uses the real clock)."""
    row = RealTimeSession(session_id=session_id, username=username,
                          created_at=created_at, closed_at=closed_at)
    db_session.add(row)
    db_session.commit()
    return row


def add_request(db_session, session_id, received_at, text="hola"):
    """Supports spec 005 T7: a realtime_transcription row received at a chosen time."""
    db_session.add(RealTimeTranscription(session_id=session_id, received_at=received_at,
                                         audio_duration_ms=100,
                                         segments=[{"start": 0.0, "end": 1.0, "text": text}]))
    db_session.commit()


def test_deadline_from_creation_without_requests(db_session, user):
    """Spec 005 AC-2.6: a session with no requests expires RTSESSION_EXP seconds after
    its creation (seconds, not days: the old timedelta(RTSESSION_EXP) bug)."""
    session = add_session(db_session, user.username, "1#articuno", created_at=NOW)

    assert session_deadline(db_session, session) == NOW + timedelta(seconds=RTSESSION_EXP)


def test_deadline_moves_with_each_request(db_session, user):
    """Spec 005 AC-2.2 and AC-2.6: each stored request moves the deadline to its received
    time + RTSESSION_EXP (sliding expiration); the latest request counts."""
    session = add_session(db_session, user.username, "1#articuno", created_at=NOW - 3 * EXP)
    add_request(db_session, "1#articuno", NOW - 2 * EXP)
    add_request(db_session, "1#articuno", NOW - EXP / 2)

    assert session_deadline(db_session, session) == NOW + EXP / 2


def test_close_expired_sessions_closes_only_idle_ones(db_session, user):
    """Spec 005 AC-2.6: the close step closes every open session idle for RTSESSION_EXP
    seconds or more, with closed_at = last request (or creation) + RTSESSION_EXP; a
    session with a recent request, and one already closed, are left as they are."""
    name = user.username
    add_session(db_session, name, "idle#articuno", created_at=NOW - 2 * EXP)
    add_session(db_session, name, "old-request#articuno", created_at=NOW - 3 * EXP)
    add_request(db_session, "old-request#articuno", NOW - EXP - timedelta(minutes=5))
    add_session(db_session, name, "on-the-deadline#articuno", created_at=NOW - EXP)
    add_session(db_session, name, "active#articuno", created_at=NOW - 3 * EXP)
    add_request(db_session, "active#articuno", NOW - timedelta(minutes=1))
    add_session(db_session, name, "closed#articuno", created_at=NOW - 3 * EXP,
                closed_at=NOW - 2 * EXP)

    closed = close_expired_sessions(db_session, NOW)

    assert sorted(closed) == ["idle#articuno", "old-request#articuno", "on-the-deadline#articuno"]
    db_session.expire_all()
    closed_at = {row.session_id: row.closed_at for row in db_session.query(RealTimeSession)}
    assert closed_at == {
        "idle#articuno": NOW - EXP,
        "old-request#articuno": NOW - timedelta(minutes=5),
        "on-the-deadline#articuno": NOW,
        "active#articuno": None,
        "closed#articuno": NOW - 2 * EXP,
    }


def test_broadcast_to_expired_session_closes_it(ingesting_client, db_session, user, user_headers,
                                                 fake_transcription):
    """Spec 005 AC-2.7: /broadcast to a session that expired but is not closed yet closes
    it (closed_at = its deadline) and ingests it (AC-3.2), answers 409 as for a closed
    session, and stores and transcribes nothing."""
    created = time_now() - 2 * EXP
    add_session(db_session, user.username, "late#articuno", created_at=created)

    response = broadcast(ingesting_client, user_headers, "late#articuno")

    assert response.status_code == 409
    assert response.json() == {"detail": "The session is closed"}
    db_session.expire_all()
    row = db_session.query(RealTimeSession).filter_by(session_id="late#articuno").one()
    assert row.closed_at == created + EXP
    assert row.ingestion_status == "done"   # closed, so ingested (AC-3.2); no requests
    assert stored_requests(db_session, "late#articuno") == []
    assert fake_transcription == []


def test_close_of_expired_session_rejected(ingesting_client, db_session, user, user_headers):
    """Spec 005 AC-2.7: /cerrarRTsession on an expired, not yet closed session closes it
    with closed_at = its deadline (not the time of this call), ingests it (AC-3.2) and
    answers 409."""
    created = time_now() - 2 * EXP
    add_session(db_session, user.username, "late#articuno", created_at=created)
    add_request(db_session, "late#articuno", created + EXP / 2)

    response = close_rt_session(ingesting_client, user_headers, "late#articuno")

    assert response.status_code == 409
    db_session.expire_all()
    row = db_session.query(RealTimeSession).filter_by(session_id="late#articuno").one()
    assert row.closed_at == created + EXP / 2 + EXP
    assert row.ingestion_status == "done"   # closed, so ingested (AC-3.2)
    assert [r.text for r in chunk_rows(db_session, session_id="late#articuno")] == ["hola"]


def test_sweeper_first_pass_runs_at_startup(restartable_app, db_session, user, monkeypatch):
    """Spec 005 AC-2.6: the sweeper starts with the app and its first pass runs at once,
    so a session that expired while the API was down is closed at startup. The real
    sweep_once runs (on the test database); the wrapper only signals when it is done."""
    created = time_now() - 2 * EXP
    add_session(db_session, user.username, "down#articuno", created_at=created)
    finished = threading.Event()
    results = []

    def sweep_and_signal(embedder):
        try:
            results.append(REAL_SWEEP_ONCE(embedder))
        finally:
            finished.set()

    monkeypatch.setattr(main, "sweep_once", sweep_and_signal)

    with TestClient(restartable_app):
        assert finished.wait(timeout=10), "the first sweep did not run at startup"

    assert results == [["down#articuno"]]
    db_session.expire_all()
    row = db_session.query(RealTimeSession).filter_by(session_id="down#articuno").one()
    assert row.closed_at == created + EXP
    assert row.ingestion_status == "done"   # the sweeper ingests what it closes (T8)


def test_failing_pass_does_not_stop_the_sweeper(caplog):
    """Spec 005 AC-2.6 and plan section 4.3: an error in one pass is logged and the loop
    goes on with the next pass; cancelling the task (shutdown) stops it."""
    calls = []

    def sweep():
        calls.append("pass")
        if len(calls) == 1:
            raise RuntimeError("database down")

    async def run():
        task = asyncio.create_task(sweep_forever(sweep, interval_secs=0))
        while len(calls) < 2:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with caplog.at_level(logging.ERROR, logger="app.sessions"):
        asyncio.run(asyncio.wait_for(run(), timeout=5))

    assert len(calls) >= 2
    assert "database down" in caplog.text



# --- T8: ingestion when a session closes (AC-2.3, AC-3.2) ------------------------------

def test_close_ingests_the_session(ingesting_client, db_session, user_headers,
                                   fake_transcription, fake_embedder):
    """Spec 005 AC-2.3, AC-3.2: /cerrarRTsession ingests the closed session before
    answering: its requests become chunks with the session_id, and its status is "done"
    after 1 attempt."""
    session_id = create_rt_session(ingesting_client, user_headers)
    for _ in range(2):
        assert broadcast(ingesting_client, user_headers, session_id).status_code == 200

    assert close_rt_session(ingesting_client, user_headers, session_id).status_code == 200

    rows = chunk_rows(db_session, session_id=session_id)
    assert [r.text for r in rows] == ["uno dos"]
    row = db_session.query(RealTimeSession).filter_by(session_id=session_id).one()
    assert (row.ingestion_status, row.ingestion_attempts) == ("done", 1)
    assert len(fake_embedder.calls) == 1


def test_close_answers_when_ingestion_fails(ingesting_client, db_session, user_headers,
                                            fake_transcription, fake_embedder):
    """Spec 005 AC-3.5: if embedding fails at close, /cerrarRTsession still answers 200
    with the full transcription; the session is closed and its status is "failed"."""
    session_id = create_rt_session(ingesting_client, user_headers)
    assert broadcast(ingesting_client, user_headers, session_id).status_code == 200
    fake_embedder.fail = True

    response = close_rt_session(ingesting_client, user_headers, session_id)

    assert response.status_code == 200
    assert response.json()["full_transcription"] == "uno"
    db_session.expire_all()
    row = db_session.query(RealTimeSession).filter_by(session_id=session_id).one()
    assert row.closed_at is not None
    assert row.ingestion_status == "failed"


def test_sweep_once_ingests_the_sessions_it_closes(db_session, user, fake_embedder,
                                                    ingestion_on_test_db):
    """Spec 005 AC-2.6, AC-3.2: a sweeper pass closes the expired session and ingests it
    with the embedder it is given; an open, active session is not touched."""
    created = time_now() - 2 * EXP
    add_session(db_session, user.username, "idle#articuno", created_at=created)
    add_request(db_session, "idle#articuno", created + EXP / 2, text="adiós")
    add_session(db_session, user.username, "active#articuno", created_at=time_now())

    assert REAL_SWEEP_ONCE(fake_embedder) == ["idle#articuno"]

    assert [r.text for r in chunk_rows(db_session, session_id="idle#articuno")] == ["adiós"]
    db_session.expire_all()
    status = {r.session_id: r.ingestion_status for r in db_session.query(RealTimeSession)}
    assert status == {"idle#articuno": "done", "active#articuno": "pending"}
