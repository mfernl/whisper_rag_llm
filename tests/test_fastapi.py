import time
import uuid
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from app.auth import create_access_token
from app.models import BatchTranscription, IWord, TranscriptionEmbeddings
from jiwer import (
    wer, Compose, ToLowerCase, RemovePunctuation, RemoveMultipleSpaces, Strip,
    ReduceToListOfListOfWords,
)
import app.main as main
from conftest import REPO_ROOT
from tests.helpers import bearer
import csv

VANILLA_WAV = REPO_ROOT / "test_audio" / "vanilla.wav"
VANILLA_MP3 = REPO_ROOT / "test_audio" / "vanilla.mp3"
# Tracked in git, so CI has them (temp_audio_RT/ is git-ignored and is the app's own
# scratch folder: /broadcast writes and deletes files there).
CHUNKS_DIR = REPO_ROOT / "audio_chopeado"
NON_WAV_DETAIL = {"detail": "Solo se permiten archivos .wav"}

ADD_IWORDS_CSV = REPO_ROOT / "assets" / "add.csv"
DELETE_IWORDS_CSV = REPO_ROOT / "assets" / "delete.csv"
# Spec 004 AC-4.4: what vanilla.wav says. The app forces language="es", so Whisper
# drops the English sentence at the end; the threshold below includes that loss.
WER_REFERENCE = (
    "Probando, probando, probando. Estamos probando la precisión del sistema de "
    "transcripción. En un lugar de la mancha, de cuyo nombre no quiero acordarme, no ha "
    "mucho tiempo que vivía un hidalgo de los de lanza en astillero, adarga antigua, "
    "rocín flaco y galgo corredor. A wizard is never late, Frodo Baggins, nor is he "
    "early, he arrives precisely when he means to."
)
# Plan section 2.7: lower case, no punctuation, single spaces, so "probando," and
# "probando" count as the same word. jiwer 4 needs the last step to split into words.
WER_TRANSFORM = Compose([
    ToLowerCase(),
    RemovePunctuation(),
    RemoveMultipleSpaces(),
    Strip(),
    ReduceToListOfListOfWords(),
])
# Measured 2026-12-11 on CPU, Whisper tiny: 0.419 (100 runs, same value each time).
# Threshold = measured + 0.10 (plan section 2.7).
WER_THRESHOLD = 0.42 + 0.10
WER_RUNS = 100  # benchmark only; about 7 s per transcription on CPU (100 runs: 12 min)

# Length of vanilla.wav, measured with pydub (len() of an AudioSegment is in ms):
# 33120 before and after the conversion to 16 kHz mono that /upload does.
VANILLA_MS = 33120

# What the fake transcription returns: Whisper's format, times as strings with two
# decimals (spec 005 section 3.3), one segment judged invalid ("...").
FAKE_SEGMENTS = [
    {"start": "0.00", "end": "2.40", "text": "Probando, probando."},
    {"start": "2.40", "end": "5.10", "text": "..."},
    {"start": "5.10", "end": "9.75", "text": "En un lugar de la mancha."},
]

@pytest.fixture
def user_headers(user):
    """Supports spec 004 R4: the Authorization header of the `user` fixture (articuno).
    The token is signed directly, not obtained through /login, so this fixture needs no
    client and works with api_client and transcribing_client alike. /login itself is
    tested in test_auth.py (spec 003)."""
    return bearer(create_access_token(user.username))


def send_wav(client, endpoint, path, headers, **params):
    """Supports spec 004 R4: PUTs one audio file the way a client does, as the
    "uploaded_file" form field, with **params as query parameters (iWordDetection is
    false unless given). Sends only the file name (path.name), like a browser, never the
    path."""
    params.setdefault("iWordDetection", False)
    with open(path, "rb") as file:
        files = {"uploaded_file": (path.name, file, "audio/x-wav")}
        return client.put(endpoint, headers=headers, params=params, files=files)

def send_csv(client, endpoint, path, headers, **params):
    """Supports spec 005 R5: POSTs a file to an IWords endpoint as the "uploaded_file" form
    field, with **params as query parameters (e.g. deleteAll=0)."""
    with open(path, "rb") as file:
        files = {"uploaded_file": (path.name, file, "text/csv")}
        return client.post(endpoint, headers=headers, params=params, files=files)


def csv_words(path):
    """Supports spec 005 R5: the words the IWords endpoints read from a CSV file: every
    cell of every row, stripped and lowercased, without repeats."""
    with open(path, newline="", encoding="utf-8") as file:
        return {cell.strip().lower() for row in csv.reader(file) for cell in row}


def create_session(client, headers):
    """Supports spec 004 AC-4.2, AC-4.3: opens a real-time session and returns its id."""
    response = client.get("/crearRTsession", headers=headers)
    assert response.status_code == 200
    return response.json()["session_id"]


def close_session(client, headers, session_id):
    """Supports spec 004 AC-4.3: closes a real-time session; returns the response."""
    return client.get("/cerrarRTsession", headers=headers, params={"RTsession_id": session_id})


@pytest.fixture
def no_transcription(monkeypatch):
    """Supports spec 004 AC-4.2: replaces generar_transcripcion with a fake that fails the
    test if it is called. async, like the original, because the endpoints await it.
    Patched in main, where the endpoints look the name up."""
    async def must_not_transcribe(*args, **kwargs):
        pytest.fail("the endpoint transcribed a file it should have rejected")

    monkeypatch.setattr(main, "generar_transcripcion", must_not_transcribe)


@pytest.fixture
def failing_transcription(monkeypatch):
    """Supports spec 004 AC-4.6: replaces generar_transcripcion with a fake that raises,
    as a crashed worker or a broken model would."""
    async def broken(*args, **kwargs):
        raise RuntimeError("transcription failed")

    monkeypatch.setattr(main, "generar_transcripcion", broken)


def test_get_openapi(api_client):
    """
    Spec 003 AC-6.1: test_fastapi.py is collected and runs without openssl, a GPU or
    Whisper; /openapi.json answers 200 (the schema Swagger UI reads).
    """
    response = api_client.get("/openapi.json")

    assert response.status_code == 200

def mock_create_idRT(data):
    # Forzar un valor estático para id_RT
    return "0#articuno"  

def test_transcribing_client_starts_model_and_worker(transcribing_client, whisper_model):
    """Spec 004 R4 (support for AC-4.1 to AC-4.4): the transcribing_client fixture runs
    lifespan with the session's Whisper model (the same object, not a second load) and
    a running transcription worker."""
    state = transcribing_client.app.state

    assert state.model is whisper_model
    assert state.worker.is_alive()


@pytest.mark.skip(reason="spec 005: real-time sessions move to the database (ADR 0002); rewrite then with the token in the Authorization header")
def test_duplicated_session(user):

    # Login para obtener el token de acceso
    response = client.post("/login", params={"username": "articuno", "password": "12345"})
    assert response.status_code == 200  
    access_token = response.json()
    
    #Mock fuerza que el idRT se comporte siempre igual
    with patch('app.main.create_idRT', side_effect=mock_create_idRT):

        response1 = client.get("/crearRTsession", params={"access_token": access_token})
        assert response1.status_code == 200
        assert "session_id" in response1.json()

        response2 = client.get("/crearRTsession", params={"access_token": access_token})
        
        assert response2.status_code == 400
        assert response2.json() == {"detail": "Sesión duplicada"}


def test_upload_wav_returns_transcription(transcribing_client, user_headers):
    """Spec 004 AC-4.1: a logged-in user uploads vanilla.wav with the token in the
    Authorization header and gets 200, its file name back and a transcription in which
    Whisper understood at least one segment (not only "..."). The words are checked by
    the word error rate test (AC-4.4)."""
    response = send_wav(transcribing_client, "/upload", VANILLA_WAV, user_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "success"
    assert body["filename"] == "vanilla.wav"
    segments = body["transcription"]
    assert segments
    assert any(s["text"] not in ("", "...") for s in segments), segments


def test_upload_rejects_non_wav(api_client, user_headers, no_transcription):
    """Spec 004 AC-4.2: /upload rejects vanilla.mp3 with 400 and transcribes nothing.
    api_client (no worker) is enough: if the endpoint wrongly transcribed, the fake would
    fail the test at once instead of waiting for a worker that isn't running."""
    response = send_wav(api_client, "/upload", VANILLA_MP3, user_headers)

    assert response.status_code == 400
    assert response.json() == NON_WAV_DETAIL


def test_broadcast_rejects_non_wav(transcribing_client, user_headers, no_transcription):
    """Spec 004 AC-4.2: /broadcast rejects vanilla.mp3 with 400 and transcribes nothing.
    The session must exist first, or the session check answers 404 before the extension
    check runs. transcribing_client gives a fresh sesiones dict, restored afterwards."""
    session_id = create_session(transcribing_client, user_headers)

    response = send_wav(transcribing_client, "/broadcast", VANILLA_MP3, user_headers,
                        RTsession_id=session_id)

    assert response.status_code == 400
    assert response.json() == NON_WAV_DETAIL


def test_realtime_session_flow(transcribing_client, user_headers):
    """Spec 004 AC-4.3: create a session, send every chunk in audio_chopeado/ to
    /broadcast (200 each, same session id), close it: 200 and a non-empty
    full_transcription. sorted(): os.listdir/glob order is arbitrary, so every machine
    sends the chunks in the same order (full_transcription follows that order)."""
    chunks = sorted(CHUNKS_DIR.glob("*.wav"))
    assert chunks, f"no chunks in {CHUNKS_DIR}"   # otherwise the loop below checks nothing
    session_id = create_session(transcribing_client, user_headers)

    for chunk in chunks:
        response = send_wav(transcribing_client, "/broadcast", chunk, user_headers,
                            RTsession_id=session_id)
        assert response.status_code == 200, (chunk.name, response.text)
        assert response.json()["session"] == session_id

    response = close_session(transcribing_client, user_headers, session_id)
    assert response.status_code == 200
    body = response.json()
    assert body["session_id"] == session_id
    assert body["full_transcription"].strip()


def test_broadcast_after_close_rejected(transcribing_client, user_headers):
    """Spec 004 AC-4.3: a chunk sent after the session is closed gets 404 (spec 003
    AC-3.5: the session no longer exists). The session check runs before the audio is
    read, so any .wav works and nothing is transcribed."""
    session_id = create_session(transcribing_client, user_headers)
    assert close_session(transcribing_client, user_headers, session_id).status_code == 200

    response = send_wav(transcribing_client, "/broadcast", VANILLA_WAV, user_headers,
                        RTsession_id=session_id)

    assert response.status_code == 404
    assert response.json() == {"detail": "No se ha encontrado la sesión"}


def test_upload_deletes_temp_file_when_transcription_fails(
        api_client, user_headers, failing_transcription, monkeypatch, tmp_path):
    """Spec 004 AC-4.6: if transcription fails in /upload, the temp audio file is deleted
    and the original error comes out (not an UnboundLocalError from the finally block).
    TestClient re-raises server exceptions, so the test sees the error itself."""
    monkeypatch.setattr(main, "TEMP_DIR", str(tmp_path))

    with pytest.raises(RuntimeError, match="transcription failed"):
        send_wav(api_client, "/upload", VANILLA_WAV, user_headers)

    assert list(tmp_path.iterdir()) == []


def test_broadcast_deletes_temp_file_when_transcription_fails(
        transcribing_client, user_headers, failing_transcription, monkeypatch, tmp_path):
    """Spec 004 AC-4.6: the same for /broadcast: temp file deleted, original error
    raised."""
    monkeypatch.setattr(main, "RT_DIR", str(tmp_path))
    session_id = create_session(transcribing_client, user_headers)

    with pytest.raises(RuntimeError, match="transcription failed"):
        send_wav(transcribing_client, "/broadcast", VANILLA_WAV, user_headers,
                 RTsession_id=session_id)

    assert list(tmp_path.iterdir()) == []

def transcribe_vanilla(client, headers):
    """Supports spec 004 AC-4.4, AC-6.1: uploads vanilla.wav to /upload, checks the 200
    and returns the segment texts joined with spaces (the hypothesis for wer())."""
    response = send_wav(client, "/upload", VANILLA_WAV, headers)
    assert response.status_code == 200
    return " ".join(segment["text"] for segment in response.json()["transcription"])


def word_error_rate(hypothesis):
    """Supports spec 004 AC-4.4, AC-6.1: WER of hypothesis against WER_REFERENCE, both
    normalised with WER_TRANSFORM."""
    return wer(
        WER_REFERENCE,
        hypothesis,
        reference_transform=WER_TRANSFORM,
        hypothesis_transform=WER_TRANSFORM,
    )


def test_word_error_rate_below_threshold(transcribing_client, user_headers):
    """Spec 004 AC-4.4: one transcription of vanilla.wav through /upload has a word error
    rate at or below WER_THRESHOLD. A broken transcription scores near 1.0."""
    score = word_error_rate(transcribe_vanilla(transcribing_client, user_headers))

    assert score <= WER_THRESHOLD, score


@pytest.mark.benchmark
def test_word_error_rate_average(transcribing_client, user_headers):
    """Spec 004 AC-6.1: average word error rate over WER_RUNS transcriptions of
    vanilla.wav; run with `python -m pytest -m benchmark -s` to see it."""
    total = 0.0
    for _ in range(WER_RUNS):
        total += word_error_rate(transcribe_vanilla(transcribing_client, user_headers))
    average = total / WER_RUNS

    print(f"Average WER over {WER_RUNS} runs: {average:.3f}")
    assert average <= WER_THRESHOLD, average


@pytest.fixture
def admin_headers(admin):
    """Supports spec 004 AC-4.5: the Authorization header of the `admin` fixture (lugia),
    signed directly like user_headers."""
    return bearer(create_access_token(admin.username))


def test_appstatus(api_client, admin_headers):
    """Spec 004 AC-4.5: an admin gets 200 from /appstatus with exactly the keys it
    documents: uptime (text "H:MM:SS"), whisper_version (text), connected_clients (int).
    Access control is tested in test_auth.py::TestAdminEndpoints (spec 003)."""
    response = api_client.get("/appstatus", headers=admin_headers)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"uptime", "whisper_version", "connected_clients"}
    assert isinstance(body["uptime"], str)
    assert isinstance(body["whisper_version"], str)
    assert isinstance(body["connected_clients"], int)


HOSTSTATUS_GPU_KEYS = {
    "gpu_device",
    "gpu_total_mem_gb",
    "gpu_reserved_mem_gb",
    "gpu_torch_mem_gb",
    "gpu_free_mem_gb",
    "gpu_temp_c",
}


def test_hoststatus_without_gpu(api_client, admin_headers, monkeypatch):
    """Spec 004 AC-5.1, Q3, Q8: with CUDA unavailable (patched, so a machine with a GPU
    tests this branch too), an admin gets 200 from /hoststatus with every key of plan
    section 2.8: CPU and RAM usage as numbers, each GPU key present and null."""
    monkeypatch.setattr(main.torch.cuda, "is_available", lambda: False)

    response = api_client.get("/hoststatus", headers=admin_headers)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"cpu_percent", "ram_percent"} | HOSTSTATUS_GPU_KEYS
    assert isinstance(body["cpu_percent"], float)
    assert isinstance(body["ram_percent"], float)
    assert all(body[key] is None for key in HOSTSTATUS_GPU_KEYS), body


def test_appstatistics(api_client, admin_headers):
    """Spec 004 AC-4.5, Q8: an admin gets 200 from /appstatistics with exactly its three
    keys (plan section 2.6): two counters (int) and the total time spent transcribing
    (text "H:MM:SS")."""
    response = api_client.get("/appstatistics", headers=admin_headers)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"total_queries", "file_transcriptions", "transcribing_time"}
    assert isinstance(body["total_queries"], int)
    assert isinstance(body["file_transcriptions"], int)
    assert isinstance(body["transcribing_time"], str)


# Spec 004 R6: load tests, opt-in (`python -m pytest -m benchmark -s`). They run on CPU
# and print timings; the app has one transcription worker, so requests sent at the same
# time are transcribed one after another and the timings measure the queue.
BENCH_UPLOADS = 20
BENCH_SESSIONS = 20
BATTLE_UPLOADS = 2
BATTLE_SESSIONS = 10
DETECTION_UPLOADS = 10


def run_concurrently(tasks):
    """Supports spec 004 AC-6.2: starts every callable in tasks at once, each in its own
    thread, and returns (their results in the same order, elapsed seconds). TestClient
    can be called from several threads: each call runs on the client's event loop."""
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = [pool.submit(task) for task in tasks]
        results = [future.result() for future in futures]
    return results, time.perf_counter() - start


def realtime_session(client, headers):
    """Supports spec 004 AC-6.2: one real-time session: create it, send every chunk in
    audio_chopeado/ to /broadcast in order, close it. Returns the /broadcast responses."""
    session_id = create_session(client, headers)
    responses = [
        send_wav(client, "/broadcast", chunk, headers, RTsession_id=session_id)
        for chunk in sorted(CHUNKS_DIR.glob("*.wav"))
    ]
    assert close_session(client, headers, session_id).status_code == 200
    return responses


@pytest.mark.benchmark
def test_subir_archivo_async(transcribing_client, user_headers):
    """Spec 004 AC-6.2: BENCH_UPLOADS uploads of vanilla.wav sent at the same time; all
    succeed; prints the total time (replaces the GPU memory numbers of the old test)."""
    def upload():
        return send_wav(transcribing_client, "/upload", VANILLA_WAV, user_headers)

    responses, seconds = run_concurrently([upload] * BENCH_UPLOADS)

    print(f"{BENCH_UPLOADS} uploads at once: {seconds:.1f} s")
    for response in responses:
        assert response.status_code == 200
        assert response.json()["status"] == "success"


@pytest.mark.benchmark
def test_subir_archivos_varias_sesiones_RT(transcribing_client, user_headers):
    """Spec 004 AC-6.2: BENCH_SESSIONS real-time sessions at the same time, each sending
    every chunk; every /broadcast answers 200; prints the total time."""
    def session():
        return realtime_session(transcribing_client, user_headers)

    sessions, seconds = run_concurrently([session] * BENCH_SESSIONS)

    print(f"{BENCH_SESSIONS} real-time sessions at once: {seconds:.1f} s")
    for responses in sessions:
        assert [r.status_code for r in responses] == [200] * len(responses)


@pytest.mark.benchmark
def test_battlefield(transcribing_client, user_headers):
    """Spec 004 AC-6.2: BATTLE_UPLOADS uploads and BATTLE_SESSIONS real-time sessions at
    the same time; every request answers 200; prints the total time."""
    def upload():
        return [send_wav(transcribing_client, "/upload", VANILLA_WAV, user_headers)]

    def session():
        return realtime_session(transcribing_client, user_headers)

    results, seconds = run_concurrently(
        [upload] * BATTLE_UPLOADS + [session] * BATTLE_SESSIONS
    )

    print(f"{BATTLE_UPLOADS} uploads + {BATTLE_SESSIONS} sessions at once: {seconds:.1f} s")
    for responses in results:
        assert [r.status_code for r in responses] == [200] * len(responses)

@pytest.mark.benchmark
def test_subir_archivo_async_word_detection(transcribing_client, user, user_headers,
                                            db_session, monkeypatch):
    """Spec 004 AC-6.2: DETECTION_UPLOADS uploads with iWordDetection=true at the same
    time; each finds "astillero" (it is in vanilla.wav); prints the total time.
    The cache is set by hand: lifespan's load_iwords reads through
    another connection, which can't see the test's uncommitted rows."""
    db_session.add(IWord(word="astillero"))
    db_session.commit()
    monkeypatch.setattr(main, "IWORDS_CACHE", ["astillero"])

    def upload():
        return send_wav(transcribing_client, "/upload", VANILLA_WAV, user_headers,
                        iWordDetection=True)

    responses, seconds = run_concurrently([upload] * DETECTION_UPLOADS)

    print(f"{DETECTION_UPLOADS} uploads with word detection at once: {seconds:.1f} s")
    for response in responses:
        assert response.status_code == 200
        assert response.json()["aviso_terminos_detectados"] == ["astillero"]


def stored_words(db_session):
    """Supports spec 005 R5: the words in the iwords table, as a set."""
    return {iword.word for iword in db_session.query(IWord).all()}


def test_admin_add_not_csv_iWords(transcribing_client, admin_headers):
    """Spec 005 AC-5.2: /addIWordsCsv rejects a file that is not .csv with 400."""
    response = send_csv(transcribing_client, "/addIWordsCsv", VANILLA_WAV, admin_headers)

    assert response.status_code == 400
    assert response.json() == {"detail": "csv file required"}


def test_admin_add_iWords(transcribing_client, admin_headers, db_session):
    """Spec 005 AC-5.1, AC-5.2: an admin adds the words of a CSV file; they are stored with
    no lastDetectedBy (NULL), because nobody has detected them yet."""
    response = send_csv(transcribing_client, "/addIWordsCsv", ADD_IWORDS_CSV, admin_headers)

    assert response.status_code == 200
    assert response.json()["add"] == ADD_IWORDS_CSV.name
    assert response.json()["status"] == "success"
    assert stored_words(db_session) == csv_words(ADD_IWORDS_CSV)
    assert all(iword.lastDetectedBy is None for iword in db_session.query(IWord).all())
    assert set(main.IWORDS_CACHE) == csv_words(ADD_IWORDS_CSV)   # the cache was reloaded


def test_admin_delete_not_csv_iWords(transcribing_client, admin_headers):
    """Spec 005 AC-5.2: /deleteIWordsCsv with deleteAll=0 rejects a file that is not .csv
    with 400."""
    response = send_csv(transcribing_client, "/deleteIWordsCsv", VANILLA_WAV, admin_headers, deleteAll=0)

    assert response.status_code == 400
    assert response.json() == {"detail": "csv file required"}


def test_admin_delete_iWords(transcribing_client, admin_headers, db_session):
    """Spec 005 AC-5.2: with deleteAll=0, only the words of the CSV file are deleted."""
    send_csv(transcribing_client, "/addIWordsCsv", ADD_IWORDS_CSV, admin_headers)

    response = send_csv(transcribing_client, "/deleteIWordsCsv", DELETE_IWORDS_CSV, admin_headers,
                        deleteAll=0)

    assert response.status_code == 200
    assert response.json()["delete"] == DELETE_IWORDS_CSV.name
    assert response.json()["status"] == "success"
    remaining = csv_words(ADD_IWORDS_CSV) - csv_words(DELETE_IWORDS_CSV)
    assert stored_words(db_session) == remaining
    assert set(main.IWORDS_CACHE) == remaining


def test_admin_delete_all_iWords(transcribing_client, admin_headers, db_session):
    """Spec 005 AC-5.2: with deleteAll=1, every word is deleted, whatever the file says."""
    send_csv(transcribing_client, "/addIWordsCsv", ADD_IWORDS_CSV, admin_headers)

    response = send_csv(transcribing_client, "/deleteIWordsCsv", DELETE_IWORDS_CSV, admin_headers,
                        deleteAll=1)

    assert response.status_code == 200
    assert response.json() == {"delete": "all", "status": "success"}
    assert stored_words(db_session) == set()
    assert main.IWORDS_CACHE == []

@pytest.fixture
def fake_transcription(monkeypatch):
    """Supports spec 005 AC-1.1, AC-1.3: replaces generar_transcripcion with a fake that
    returns FAKE_SEGMENTS (a new copy each call), so storage tests take milliseconds
    instead of a Whisper run, and know exactly what was "transcribed"."""
    async def transcribe(*args, **kwargs):
        return [dict(segment) for segment in FAKE_SEGMENTS]

    monkeypatch.setattr(main, "generar_transcripcion", transcribe)


def stored_batches(db_session):
    """Supports spec 005 T3: every batch_transcription row, read again from the database
    (expire_all drops the copies the session keeps of objects the endpoint created)."""
    db_session.expire_all()
    return db_session.query(BatchTranscription).all()


def test_upload_stores_batch(ingesting_client, db_session, user, user_headers, fake_transcription):
    """Spec 005 AC-1.1: a successful /upload stores one batch_transcription row with a new
    batch_id (a UUID4, also returned in the response), the user's username, the time the
    request was received (timezone-aware), the audio duration in ms. Its ingestion status
    is done, because /upload ingests it before answering (T5)."""
    before = datetime.now(timezone.utc)
    response = send_wav(ingesting_client, "/upload", VANILLA_WAV, user_headers)
    after = datetime.now(timezone.utc)

    assert response.status_code == 200, response.text
    rows = stored_batches(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert response.json()["batch_id"] == row.batch_id
    assert uuid.UUID(row.batch_id).version == 4
    assert row.username == user.username
    assert row.received_at.tzinfo is not None
    assert before <= row.received_at <= after
    assert row.audio_duration_ms == VANILLA_MS
    assert row.ingestion_status == "done"


def test_upload_stores_numeric_segments(ingesting_client, db_session, user, user_headers,
                                        fake_transcription):
    """Spec 005 AC-1.1 (plan P3): the stored segments have start and end as numbers, the
    response keeps them as strings, as before, so no client breaks. The "..." segment is
    stored too: the chunker skips it later (AC-3.4)."""
    response = send_wav(ingesting_client, "/upload", VANILLA_WAV, user_headers)

    assert response.json()["transcription"] == FAKE_SEGMENTS
    assert stored_batches(db_session)[0].segments == [
        {"start": 0.0, "end": 2.4, "text": "Probando, probando."},
        {"start": 2.4, "end": 5.1, "text": "..."},
        {"start": 5.1, "end": 9.75, "text": "En un lugar de la mancha."},
    ]


def test_each_upload_gets_its_own_batch_id(ingesting_client, db_session, user, user_headers,
                                           fake_transcription):
    """Spec 005 AC-1.1: two uploads of the same file are two rows with different
    batch_ids (a new one per request, not derived from the file)."""
    first = send_wav(ingesting_client, "/upload", VANILLA_WAV, user_headers).json()["batch_id"]
    second = send_wav(ingesting_client, "/upload", VANILLA_WAV, user_headers).json()["batch_id"]

    assert first != second
    assert {row.batch_id for row in stored_batches(db_session)} == {first, second}


def test_failed_transcription_stores_no_batch(api_client, db_session, user, user_headers,
                                              failing_transcription):
    """Spec 005 AC-1.2: if transcription fails, no batch_transcription row is stored.
    TestClient re-raises the server's exception, so the test sees the error itself."""
    with pytest.raises(RuntimeError, match="transcription failed"):
        send_wav(api_client, "/upload", VANILLA_WAV, user_headers)

    assert stored_batches(db_session) == []


def test_stored_segments_equal_returned(transcribing_client, db_session, user, user_headers):
    """Spec 005 AC-1.3 (plan P3): with the real Whisper model, the stored segments have the
    same texts and times as the ones returned to the client, times compared as numbers
    ("2.40" in the response, 2.4 in the database)."""
    response = send_wav(transcribing_client, "/upload", VANILLA_WAV, user_headers)

    assert response.status_code == 200, response.text
    returned = [(float(s["start"]), float(s["end"]), s["text"])
                for s in response.json()["transcription"]]
    stored = [(s["start"], s["end"], s["text"]) for s in stored_batches(db_session)[0].segments]
    assert stored == returned


def test_to_stored_segments_converts_times():
    """Spec 005 AC-1.1 (plan section 3.3): to_stored_segments() turns Whisper's string
    times into numbers, keeps the texts as they are (including "..."), and returns a new
    list: the response still needs the strings."""
    out = [dict(segment) for segment in FAKE_SEGMENTS]

    stored = main.to_stored_segments(out)

    assert stored == [
        {"start": 0.0, "end": 2.4, "text": "Probando, probando."},
        {"start": 2.4, "end": 5.1, "text": "..."},
        {"start": 5.1, "end": 9.75, "text": "En un lugar de la mancha."},
    ]
    assert out == FAKE_SEGMENTS   # the input is not changed
    assert main.to_stored_segments([]) == []



def chunk_rows(db_session, batch_id):
    """Supports spec 005 T5: the trcpt_embedding rows of one batch, ordered by start."""
    return (db_session.query(TranscriptionEmbeddings).filter_by(batch_id=batch_id)
            .order_by(TranscriptionEmbeddings.start_time).all())


def test_upload_ingests_the_batch(ingesting_client, db_session, user, user_headers,
                                  fake_transcription, fake_embedder):
    """Spec 005 AC-3.1, AC-3.5: after a successful /upload the batch has its chunks in
    trcpt_embedding (text, times in ms, a 384-number vector, the batch_id) and its status
    is "done" after 1 attempt. FAKE_SEGMENTS last 9.75 s, so they make one chunk, and
    the "..." segment is not in its text (AC-3.4)."""
    response = send_wav(ingesting_client, "/upload", VANILLA_WAV, user_headers)

    assert response.status_code == 200, response.text
    row = stored_batches(db_session)[0]
    assert row.ingestion_status == "done"
    assert row.ingestion_attempts == 1
    chunks = chunk_rows(db_session, row.batch_id)
    assert [(c.start_time, c.end_time, c.text) for c in chunks] == [
        (0, 9750, "Probando, probando. En un lugar de la mancha."),
    ]
    assert len(chunks[0].embedding) == 384
    assert len(fake_embedder.calls) == 1   # the model runs once per batch


def test_upload_answers_200_when_embedding_fails(ingesting_client, db_session, user,
                                                 user_headers, fake_transcription,
                                                 fake_embedder):
    """Spec 005 AC-3.5 (Q10): if embedding fails, /upload still answers 200 with the
    transcription and the batch_id; the batch stays stored with status "failed" after 1
    attempt, and no chunk is stored."""
    fake_embedder.fail = True

    response = send_wav(ingesting_client, "/upload", VANILLA_WAV, user_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["transcription"] == FAKE_SEGMENTS
    row = stored_batches(db_session)[0]
    assert body["batch_id"] == row.batch_id
    assert row.ingestion_status == "failed"
    assert row.ingestion_attempts == 1
    assert chunk_rows(db_session, row.batch_id) == []
