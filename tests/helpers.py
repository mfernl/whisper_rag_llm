"""Plain helper functions shared by several test files (not fixtures: those live in
conftest.py, where pytest finds them without an import). The name does not start with
test_, so pytest does not collect this module."""
import io
import wave

from app.models import TranscriptionEmbeddings


def login(client, username="articuno", password="12345"):
    """Supports spec 003 AC-3.3: logs in the way OAuth2PasswordRequestForm expects, with the
    credentials as a form body (data=), never as query parameters (params=)."""
    return client.post("/login", data={"username": username, "password": password})


def bearer(token):
    """Supports spec 003 AC-3.1: the Authorization header of RFC 6750 section 2.1."""
    return {"Authorization": f"Bearer {token}"}


def silent_wav(ms=100):
    """Supports spec 005 R2: the "uploaded_file" form field with a real WAV of `ms`
    milliseconds of silence (16 kHz mono, 16-bit), for endpoints that decode the audio
    before transcribing; the transcription itself is faked in those tests."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * (16 * ms))
    return {"uploaded_file": ("chunk.wav", buffer.getvalue(), "audio/wav")}


def create_rt_session(client, headers):
    """Supports spec 004 AC-4.2, AC-4.3 and spec 005 R2: opens a real-time session and
    returns its id."""
    response = client.get("/crearRTsession", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def close_rt_session(client, headers, session_id):
    """Supports spec 004 AC-4.3 and spec 005 R2: closes a real-time session; returns the
    response."""
    return client.get("/cerrarRTsession", headers=headers, params={"RTsession_id": session_id})


def chunk_rows(db_session, batch_id=None, *, session_id=None):
    """Supports spec 005 T5, T8: the trcpt_embedding rows of one batch (batch_id) or one
    real-time session (session_id), in time order, read again from the database
    (expire_all drops the session's cached copies)."""
    assert (batch_id is None) != (session_id is None), "give exactly one source"
    db_session.expire_all()
    source = {"batch_id": batch_id} if batch_id is not None else {"session_id": session_id}
    return (db_session.query(TranscriptionEmbeddings)
            .filter_by(**source)
            .order_by(TranscriptionEmbeddings.start_time)
            .all())
