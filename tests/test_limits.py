"""Spec 005 R4: limits on what a user can send (plan section 3).

T10: the size limits. The file part of a multipart form is already spooled by Starlette
(at most 1 MB in memory, the rest on disk) when the endpoint runs, so its size is known
before the endpoint reads a byte (plan section 3.1).
"""
import io

import pytest
from fastapi import HTTPException, UploadFile

import app.main as main
from app.limits import MAX_BROADCAST_BYTES, MAX_UPLOAD_BYTES, check_size
from app.models import BatchTranscription, RealTimeTranscription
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


def test_upload_over_25_mb_rejected(api_client, db_session, user_headers, no_transcription):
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
