from app.main import app
import asyncio
import pytest
from httpx import ASGITransport, AsyncClient
import torch
from app.auth import create_access_token
from datetime import datetime, timedelta
from unittest.mock import patch
import statistics
import os
from jiwer import (
    wer, Compose, ToLowerCase, RemovePunctuation, RemoveMultipleSpaces, Strip,
    ReduceToListOfListOfWords,
)
import app.main as main
from conftest import REPO_ROOT
from tests.helpers import bearer

VANILLA_WAV = REPO_ROOT / "test_audio" / "vanilla.wav"
VANILLA_MP3 = REPO_ROOT / "test_audio" / "vanilla.mp3"
# Tracked in git, so CI has them (temp_audio_RT/ is git-ignored and is the app's own
# scratch folder: /broadcast writes and deletes files there).
CHUNKS_DIR = REPO_ROOT / "audio_chopeado"
NON_WAV_DETAIL = {"detail": "Solo se permiten archivos .wav"}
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


@pytest.fixture
def user_headers(user):
    """Supports spec 004 R4: the Authorization header of the `user` fixture (articuno).
    The token is signed directly, not obtained through /login, so this fixture needs no
    client and works with api_client and transcribing_client alike. /login itself is
    tested in test_auth.py (spec 003)."""
    return bearer(create_access_token(user.username))


def send_wav(client, endpoint, path, headers, **params):
    """Supports spec 004 R4: PUTs one audio file the way a client does, as the
    "uploaded_file" form field, with iWordDetection=false plus **params as query
    parameters. Sends only the file name (path.name), like a browser, never the path."""
    params["iWordDetection"] = False
    with open(path, "rb") as file:
        files = {"uploaded_file": (path.name, file, "audio/x-wav")}
        return client.put(endpoint, headers=headers, params=params, files=files)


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


@pytest.mark.skip(reason="spec 004: needs Whisper, the test audio and a CUDA GPU (torch.cuda); load test or benchmark, decide there whether it runs in CI; rewrite with a header token (spec 003 removed query tokens and soyadmin)")
async def test_subir_archivo_async():
    result = []
    for i in range(5):
        usuarios = 20
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as ac:
            file_path = "../test_audio/vanilla.wav"   # Ruta del archivo real

            async def subir_archivo():
            # Abrir el archivo en modo binario
                with open(file_path, "rb") as file:
                    files = {"uploaded_file": (file_path, file, "audio/x-wav")}
                    return await ac.put("/upload", params={"access_token": "soyadmin", "iWordDetection": False}, files=files)
            
            gpu_usages = []

            async def medir_gpu():
                #Medir el uso de la memoria 
                while not test_done:
                    uso_gpu = torch.cuda.memory_allocated(0) / 1e9  # Convertir a GB
                    gpu_usages.append(uso_gpu)
                    await asyncio.sleep(0.5) 

            test_done = False
            task_monitor = asyncio.create_task(medir_gpu())
            startTime = datetime.now()
            response = await asyncio.gather(*[subir_archivo() for _ in range(usuarios)])
            endtime = datetime.now()
            test_done = True
            await task_monitor 
            #response = await subir_archivo()#un audio solo
            tiempo = endtime - startTime
            out = (str(timedelta(seconds=int(tiempo.total_seconds()))))

            avg_gpu_usage = statistics.mean(gpu_usages) if gpu_usages else 0
            peak_gpu_usage = max(gpu_usages) if gpu_usages else 0

            print(f"Tiempo transcribiendo con {usuarios} usuarios: {out}")
            print(f"Uso medio de GPU: {avg_gpu_usage:.2f} GB")
            print(f"Pico de memoria GPU: {peak_gpu_usage:.2f} GB")

            result.append(f"Tiempo transcribiendo con {usuarios} usuarios: {out} \nUso medio de GPU: {avg_gpu_usage:.2f} GB \nPico de memoria GPU: {peak_gpu_usage:.2f} GB")
            
            for resp in response:
                json_data = resp.json()
                assert json_data["filename"] == "../test_audio/vanilla.wav"
                assert json_data["status"] == "success"

    for i in result:
        print(i)



@pytest.mark.skip(reason="spec 004: needs Whisper, the test audio and a CUDA GPU (torch.cuda); load test or benchmark, decide there whether it runs in CI; rewrite with a header token (spec 003 removed query tokens and soyadmin)")
async def test_subir_archivos_varias_sesiones_RT():
    result = []
    for i in range(5):
        rutaArchivos = "../audio_chopeado/" 
        token = client.post("/login", params={"username": "articuno", "password": "12345"})
        assert token.status_code == 200
        num_sesiones = 20
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as ac:
            
            archivos = os.listdir(rutaArchivos)

            async def real_time():
                sesion = await ac.get("/crearRTsession", params={"access_token": token.json()})
                rtId = sesion.json()["session_id"]
                assert sesion.status_code == 200

                responses = []

                for audio in archivos:
                    file_path = os.path.join(rutaArchivos,audio)
                    with open(file_path, "rb") as file:
                        files = {"uploaded_file": (file_path, file, "audio/x-wav")}
                        
                        # Hacer la petición PUT con el archivo real
                        res = await ac.put("/broadcast", params={"access_token": token.json(), "RTsession_id": rtId, "iWordDetection": False}, files=files)
                        responses.append(res)
                return responses
                

            startTime = datetime.now()
            all_sessions = await asyncio.gather(*[real_time() for _ in range(num_sesiones)])
            endTime = datetime.now()

            for sesion in all_sessions:
                for response in sesion:
                    assert response.status_code == 200
            #print(sesiones)

            tiempo = endTime - startTime
            out = (str(timedelta(seconds=int(tiempo.total_seconds()))))
            result.append(f"Tiempo en crear {num_sesiones} sesiones y transcribir: {out}")
            print(f"Tiempo en crear {num_sesiones} sesiones y transcribir: {out}")
        
        for i in result:
            print(i)

@pytest.mark.skip(reason="spec 004: needs Whisper, the test audio and a CUDA GPU (torch.cuda); load test or benchmark, decide there whether it runs in CI; rewrite with a header token (spec 003 removed query tokens and soyadmin)")
async def test_battlefield():
    rutaRT = "../audio_chopeado/"
    usuarios = 2
    num_sesiones = 10
    #login
    token = client.post("/login", params={"username": "articuno", "password": "12345"})
    assert token.status_code == 200

    file_path = "../test_audio/vanilla.wav" 
    archivosRT = os.listdir(rutaRT)
    
    gpu_usages = []
    
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000"
    ) as ac:
        
        async def subir_archivo():
        # Abrir el archivo en modo binario
            with open(file_path, "rb") as file:
                files = {"uploaded_file": (file_path, file, "audio/x-wav")}
                return await ac.put("/upload", params={"access_token": "soyadmin", "iWordDetection": False}, files=files)
        

        async def medir_gpu():
            #Medir el uso de la memoria 
            while not test_done:
                uso_gpu = torch.cuda.memory_allocated(0) / 1e9  # Convertir a GB
                gpu_usages.append(uso_gpu)
                await asyncio.sleep(0.5) 

        async def real_time():
            sesion = await ac.get("/crearRTsession", params={"access_token": token.json()})
            rtId = sesion.json()["session_id"]
            print(f"sesión creada: {rtId}")
            assert sesion.status_code == 200

            responses = []

            for audio in archivosRT:
                file_path = os.path.join(rutaRT, audio)
                with open(file_path, "rb") as file:
                    files = {"uploaded_file": (file_path, file, "audio/x-wav")}
                    
                    # Hacer la petición PUT con el archivo real
                    res = await ac.put("/broadcast", params={"access_token": token.json(), "RTsession_id": rtId, "iWordDetection": False}, files=files)
                    responses.append(res)
                await asyncio.sleep(0.1)
            return responses

        test_done = False
        task_monitor = asyncio.create_task(medir_gpu())
        startTime = datetime.now()
        upload_tasks = [asyncio.create_task(subir_archivo()) for _ in range(usuarios)]

        rt_tasks = [asyncio.create_task(real_time()) for _ in range(num_sesiones)]

        all_tasks = await asyncio.gather(*upload_tasks, *rt_tasks)

        endtime = datetime.now()
        test_done = True
        await task_monitor 

        tiempo = endtime - startTime
        out = (str(timedelta(seconds=int(tiempo.total_seconds()))))

        avg_gpu_usage = statistics.mean(gpu_usages) if gpu_usages else 0
        peak_gpu_usage = max(gpu_usages) if gpu_usages else 0

        print(f"Tiempo transcribiendo con {usuarios} usuarios y {num_sesiones} sesiones: {out}")
        print(f"Uso medio de GPU: {avg_gpu_usage:.2f} GB")
        print(f"Pico de memoria GPU: {peak_gpu_usage:.2f} GB")


        for resp in all_tasks:
            if isinstance(resp, list):  # Respuestas RT
                for r in resp:
                    assert r.status_code == 200
                    data = r.json()
                    print(f"RT transcription: {data['session']}")
            else:  # Respuesta upload
                assert resp.status_code == 200
                print(f"Upload: {resp.json()['status']}")
        
@pytest.mark.skip(reason="spec 005: IWord(word=...) fails until the lastDetectedBy default is fixed; rewrite with an admin token in the header (spec 003 removed adminUname/adminpswd)")
def test_admin_add_not_csv_iWords():
    csv = "../assets/controlador_gpu.py"

    with open(csv, "rb") as file:
        files = {"uploaded_file": (csv, file, "type=text/csv")}
        response = client.post("/addIWordsCsv", params={"adminUname": "Marco", "adminpswd": "12345"}, files = files)


    print(response.json())
    assert response.status_code == 400
    assert response.json() == {"detail": "csv file required"}

@pytest.mark.skip(reason="spec 005: IWord(word=...) fails until the lastDetectedBy default is fixed; rewrite with an admin token in the header (spec 003 removed adminUname/adminpswd)")
def test_admin_add_iWords():
    csv = "../assets/add.csv"

    with open(csv, "rb") as file:
        files = {"uploaded_file": (csv, file, "type=text/csv")}
        response = client.post("/addIWordsCsv", params={"adminUname": "Marco", "adminpswd": "12345"}, files = files)


    print(response.json())
    assert response.status_code == 200
    assert response.json()["add"] == "csv_file"


@pytest.mark.skip(reason="spec 004: needs Whisper, the test audio and a CUDA GPU (torch.cuda); load test or benchmark, decide there whether it runs in CI; rewrite with a header token (spec 003 removed query tokens and soyadmin)")
async def test_subir_archivo_async_word_detection():
    usuarios = 10
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()
    token = client.post("/login", params={"username": "articuno", "password": "12345"})
    assert token.status_code == 200

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000"
    ) as ac:
        file_path = "../test_audio/vanilla.wav"   # Ruta del archivo real

        async def subir_archivo():
        # Abrir el archivo en modo binario
            with open(file_path, "rb") as file:
                files = {"uploaded_file": (file_path, file, "audio/x-wav")}
                return await ac.put("/upload", params={"access_token": token.json(), "iWordDetection": True}, files=files)
        
        gpu_usages = []

        async def medir_gpu():
            #Medir el uso de la memoria 
            while not test_done:
                uso_gpu = torch.cuda.memory_allocated(0) / 1e9  # Convertir a GB
                gpu_usages.append(uso_gpu)
                await asyncio.sleep(0.5) 

        test_done = False
        task_monitor = asyncio.create_task(medir_gpu())
        startTime = datetime.now()
        response = await asyncio.gather(*[subir_archivo() for _ in range(usuarios)])
        endtime = datetime.now()
        test_done = True
        await task_monitor 
        #response = await subir_archivo()#un audio solo
        tiempo = endtime - startTime
        out = (str(timedelta(seconds=int(tiempo.total_seconds()))))

        avg_gpu_usage = statistics.mean(gpu_usages) if gpu_usages else 0
        peak_gpu_usage = max(gpu_usages) if gpu_usages else 0

        print(f"Tiempo transcribiendo con {usuarios} usuarios: {out}")
        print(f"Uso medio de GPU: {avg_gpu_usage:.2f} GB")
        print(f"Pico de memoria GPU: {peak_gpu_usage:.2f} GB")
        
        for resp in response:
            json_data = resp.json()
            assert json_data["filename"] == "../test_audio/vanilla.wav"
            assert json_data["status"] == "success"
            print(json_data["aviso_terminos_detectados"])
            assert json_data["aviso_terminos_detectados"][0] == "astillero"


@pytest.mark.skip(reason="spec 005: IWord(word=...) fails until the lastDetectedBy default is fixed; rewrite with an admin token in the header (spec 003 removed adminUname/adminpswd)")
def test_admin_delete_not_csv_iWords():
    csv = "../assets/controlador_gpu.py"

    with open(csv, "rb") as file:
        files = {"uploaded_file": (csv, file, "type=text/csv")}
        response = client.post("/deleteIWordsCsv", params={"deleteAll": 0,"adminUname": "Marco", "adminpswd": "12345"}, files = files)


    print(response.json())
    assert response.status_code == 400
    assert response.json() == {"detail": "csv file required"}

@pytest.mark.skip(reason="spec 005: IWord(word=...) fails until the lastDetectedBy default is fixed; rewrite with an admin token in the header (spec 003 removed adminUname/adminpswd)")
def test_admin_delete_iWords():
    csv = "../assets/delete.csv"

    with open(csv, "rb") as file:
        files = {"uploaded_file": (csv, file, "type=text/csv")}
        response = client.post("/deleteIWordsCsv", params={"deleteAll": 0,"adminUname": "Marco", "adminpswd": "12345"}, files = files)

    print(f"\nDELETE {response.json()}\n")
    assert response.status_code == 200
    assert response.json()["delete"] == "csv_file"

@pytest.mark.skip(reason="spec 005: IWord(word=...) fails until the lastDetectedBy default is fixed; rewrite with an admin token in the header (spec 003 removed adminUname/adminpswd)")
def test_admin_delete_all_iWords():
    csv = "../assets/delete.csv"

    with open(csv, "rb") as file:
        files = {"uploaded_file": (csv, file, "type=text/csv")}
        response = client.post("/deleteIWordsCsv", params={"deleteAll": 1,"adminUname": "Marco", "adminpswd": "12345"}, files = files)


    print(response.json())
    assert response.status_code == 200
    assert response.json()["status"] == "success"



