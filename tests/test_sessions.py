"""Spec 005 R2: real-time sessions kept in the database (T6, plan section 4.2, ADR 0002).

Whisper is faked (fake_transcription): these tests check what is stored and when, not
what Whisper hears; test_fastapi.py has the real-model session flow (spec 004 AC-4.3).
"""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

import app.main as main
from app.auth import create_access_token
from app.models import RealTimeSession, RealTimeTranscription, User, time_now
from app.security import hash_password
from app.sessions import close_session
from tests.helpers import bearer, silent_wav


@pytest.fixture
def headers(user):
    """Supports spec 005 R2: the Authorization header of the `user` fixture (articuno)."""
    return bearer(create_access_token(user.username))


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


def create(client, headers):
    """Supports spec 005 R2: opens a session and returns its id."""
    response = client.get("/crearRTsession", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def broadcast(client, headers, session_id, ms=100):
    """Supports spec 005 R2: sends one chunk of `ms` ms of silence to the session."""
    return client.put("/broadcast", headers=headers, files=silent_wav(ms),
                      params={"RTsession_id": session_id, "iWordDetection": False})


def close(client, headers, session_id):
    """Supports spec 005 R2: closes the session; returns the response."""
    return client.get("/cerrarRTsession", headers=headers, params={"RTsession_id": session_id})


def stored_requests(db_session, session_id):
    """Supports spec 005 R2: the session's realtime_transcription rows, in received order."""
    return (db_session.query(RealTimeTranscription).filter_by(session_id=session_id)
            .order_by(RealTimeTranscription.received_at, RealTimeTranscription.id).all())


def test_create_stores_session(api_client, db_session, user, headers):
    """Spec 005 AC-2.1: /crearRTsession stores an rt_session row with the session_id,
    the user's username and the creation date-time in UTC; the session starts open and
    with its ingestion pending."""
    before = datetime.now(timezone.utc)
    session_id = create(api_client, headers)
    after = datetime.now(timezone.utc)

    row = db_session.query(RealTimeSession).filter_by(session_id=session_id).one()
    assert row.username == user.username
    assert before <= row.created_at <= after   # aware: comparing with naive would raise
    assert row.closed_at is None
    assert row.ingestion_status == "pending"


def test_broadcast_stores_one_row_per_request(api_client, db_session, headers, fake_transcription):
    """Spec 005 AC-2.2: each /broadcast stores one realtime_transcription row linked to
    the session, with the received date-time (UTC), the audio duration in ms and the
    segments with numeric times, before answering."""
    session_id = create(api_client, headers)
    before = datetime.now(timezone.utc)

    assert broadcast(api_client, headers, session_id, ms=100).status_code == 200
    assert broadcast(api_client, headers, session_id, ms=250).status_code == 200

    rows = stored_requests(db_session, session_id)
    assert [r.audio_duration_ms for r in rows] == [100, 250]
    assert [r.segments for r in rows] == [
        [{"start": 0.0, "end": 1.5, "text": "uno"}],
        [{"start": 0.0, "end": 1.5, "text": "dos"}],
    ]
    assert all(r.received_at >= before for r in rows)


def test_close_returns_texts_in_order_and_sets_closed_at(api_client, db_session, headers,
                                                         fake_transcription):
    """Spec 005 AC-2.3: /cerrarRTsession records the close date-time and returns the
    text built from the stored rows, in received order."""
    session_id = create(api_client, headers)
    for _ in range(3):
        assert broadcast(api_client, headers, session_id).status_code == 200

    response = close(api_client, headers, session_id)

    assert response.status_code == 200
    assert response.json() == {"session_id": session_id, "full_transcription": "uno dos tres"}
    row = db_session.query(RealTimeSession).filter_by(session_id=session_id).one()
    assert row.closed_at is not None


def test_owner_and_404_read_from_database(api_client, db_session, user, headers):
    """Spec 005 AC-2.4: the owner check reads rt_session, not memory. A row inserted
    straight into the database (never seen by the API) can be closed by its owner and
    gets 403 for another user; an unknown id gets 404."""
    db_session.add(User(username="zapdos", password=hash_password("54321")))
    db_session.add(RealTimeSession(session_id="7#articuno", username=user.username))
    db_session.commit()
    zapdos = bearer(create_access_token("zapdos"))

    assert close(api_client, zapdos, "7#articuno").status_code == 403
    assert close(api_client, headers, "0#nobody").status_code == 404
    assert close(api_client, headers, "7#articuno").status_code == 200


def test_broadcast_on_closed_session_rejected(api_client, db_session, headers, fake_transcription):
    """Spec 005 AC-2.5: /broadcast on a closed session answers 409 and stores nothing;
    the check runs before Whisper, so nothing is transcribed either."""
    session_id = create(api_client, headers)
    assert close(api_client, headers, session_id).status_code == 200

    response = broadcast(api_client, headers, session_id)

    assert response.status_code == 409
    assert response.json() == {"detail": "La sesión está cerrada"}
    assert stored_requests(db_session, session_id) == []
    assert fake_transcription == []


def test_close_twice_rejected(api_client, db_session, headers):
    """Spec 005 plan section 4.2: closing a closed session answers 409 (same rule as
    /broadcast) and keeps the first close time."""
    session_id = create(api_client, headers)
    assert close(api_client, headers, session_id).status_code == 200
    first = db_session.query(RealTimeSession).filter_by(session_id=session_id).one().closed_at

    response = close(api_client, headers, session_id)

    assert response.status_code == 409
    db_session.expire_all()
    assert db_session.query(RealTimeSession).filter_by(session_id=session_id).one().closed_at == first


def test_closed_during_transcription_stores_nothing(api_client, db_session, headers, monkeypatch):
    """Spec 005 AC-2.5 and plan section 4.2: if the session is closed while Whisper runs
    (by the owner or by T7's sweeper), the second check finds it closed: 409, nothing
    stored. The fake transcription closes the session itself, through the request's
    database session (the test's db_session)."""
    session_id = create(api_client, headers)

    async def closes_meanwhile(nombre, input_dir):
        db_session.execute(update(RealTimeSession)
                           .where(RealTimeSession.session_id == session_id)
                           .values(closed_at=time_now()))
        return [{"start": "0.00", "end": "1.50", "text": "tarde"}]

    monkeypatch.setattr(main, "generar_transcripcion", closes_meanwhile)

    response = broadcast(api_client, headers, session_id)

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
    return main.app


def test_session_survives_restart(restartable_app, db_session, headers, fake_transcription):
    """Spec 005 AC-2.8: a session created before a restart, and the request stored before
    it, are still usable after it: /broadcast stores, /cerrarRTsession returns both
    texts."""
    with TestClient(restartable_app) as before_restart:
        session_id = create(before_restart, headers)
        assert broadcast(before_restart, headers, session_id).status_code == 200

    with TestClient(restartable_app) as after_restart:
        assert broadcast(after_restart, headers, session_id).status_code == 200
        response = close(after_restart, headers, session_id)

    assert response.status_code == 200
    assert response.json()["full_transcription"] == "uno dos"


def test_no_sessions_in_memory():
    """Spec 005 AC-2.9: the in-memory sesiones dict and its owner check are gone; the
    sessions live only in the database (constitution section 5, Persistence)."""
    assert not hasattr(main, "sesiones")
    assert not hasattr(main, "check_session_owner")
