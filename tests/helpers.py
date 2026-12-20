"""Plain helper functions shared by several test files (not fixtures: those live in
conftest.py, where pytest finds them without an import). The name does not start with
test_, so pytest does not collect this module."""
import io
import wave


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
