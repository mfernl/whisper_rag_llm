from fastapi import FastAPI, UploadFile, HTTPException, Depends, Body, Request
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from pydantic import AfterValidator, BaseModel, StringConstraints
from typing import Annotated, Literal
import os
from pydub import AudioSegment
import random
import subprocess
import io
from io import StringIO
import torch
from datetime import datetime,timedelta, timezone
import whisper
import warnings
import psutil
import asyncio
from queue import Queue
from threading import Thread
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.database import get_db, SessionLocal, get_engine
from app.config import configure_logging, get_secret_key, get_whisper_cache_dir
from app.models import (User, IWord, WordDetectionLog, BatchTranscription, RealTimeSession,
                        RealTimeTranscription, time_now)
from app.sessions import (close_expired_sessions, close_if_expired, close_session,
                          full_transcription, get_owned_session, require_open, store_request,
                          sweep_forever)
from app.security import hash_password, verify_password
import csv
from contextlib import asynccontextmanager, suppress
from functools import partial
import threading
import uuid
from zoneinfo import ZoneInfo, available_timezones
from app.auth import (check_logout, check_refresh_token, create_access_token, create_refresh_token,
                      require_admin, require_user, revoke_family)
from app.agent import AgentResponse, ask_agent
from app.agent_llm import load_agent_llm
from app.ask import AskResponse, ask_question
from app.embeddings import Embedder, load_embedding_model
from app.ingestion import BatchSource, IngestionSource, SessionSource, ingest
from app.limits import MAX_BROADCAST_BYTES, MAX_UPLOAD_BYTES, check_quota, check_size
from app.llm import load_answer_generator
warnings.simplefilter(action="ignore",category=FutureWarning)


LOAD_MODEL = "tiny"
WHISPER_VERSION = "v20240930"
CONNECTED_CLIENTS = 0
QUERIES_RECEIVED = 0
FILE_TRANSCRIPTIONS = 0
TIME_SPENT_TRANSCRIPTING = timedelta()

DEVICE = "cpu"
WORKER_STOP_TIMEOUT_SECS = 10   # at shutdown, wait this long for a transcription in progress

IWORDS_CACHE = []
IWORDS_LOCK = threading.Lock()

server_start_time = datetime.now()

transcription_queue = Queue() #cola para manejar todas las peticiones

def load_whisper_model():
    """Loads Whisper. Called once, at startup (spec 003 AC-6.2); tests replace it with a fake."""
    return whisper.load_model(LOAD_MODEL, device=DEVICE, download_root=get_whisper_cache_dir())


# Startup runs up to "yield", shutdown runs after it (spec 003 plan section 2.8).
# No accounts are created here: admins come from "python -m app.create_admin" (spec 003 Q6).
@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()   # first, so a failure below can already be logged (spec 006 AC-6.5)
    get_engine()      # spec 002 AC-3.1: without POSTGRES_* the app refuses to start
    get_secret_key()  # spec 003 AC-2.1: without SECRET_KEY the app refuses to start
    with SessionLocal() as db:   # outside a request: closed when the "with" ends (AC-5.2)
        load_iwords(db)

    app.state.model = load_whisper_model()
    app.state.embedder = load_embedding_model()
    app.state.answer_generator = load_answer_generator()   # None without a key (spec 006 AC-6.2)
    app.state.agent_llm = load_agent_llm()   # None without a key (spec 007 AC-1.5)
    app.state.worker = Thread(target=transcription_worker, args=(app.state.model,), daemon=True)
    app.state.worker.start()
    # The sweeper closes expired real-time sessions (spec 005 AC-2.6). Kept on app.state:
    # the event loop holds only a weak reference to a task, so an unreferenced task can be
    # garbage-collected mid-run (Python docs, asyncio.create_task). sweep_once is looked up
    # here, at startup, so tests can replace it; partial() gives it the embedder (T8).
    app.state.sweeper = asyncio.create_task(sweep_forever(partial(sweep_once, app.state.embedder)))
    try:
        yield
    finally:
        # Cancel and wait: the loop stops at its next await. A pass already running in its
        # thread finishes on its own; its commits are per session, so nothing is half done.
        app.state.sweeper.cancel()
        with suppress(asyncio.CancelledError):
            await app.state.sweeper
        transcription_queue.put(None)   # the worker exits when it reads None
        app.state.worker.join(timeout=WORKER_STOP_TIMEOUT_SECS)
        print("Cierre de API completado.")


app = FastAPI(docs_url=None, redoc_url=None, lifespan=lifespan)


def sweep_once(embedder: Embedder) -> list[str]:
    """One sweeper pass (spec 005 AC-2.6, AC-3.2): close the expired sessions, ingest each
    one, and return their ids. Runs in a worker thread, so it opens its own SessionLocal()
    (a Session must not be shared between threads). ingest() handles an embedding error
    itself (status "failed"), so one bad session doesn't stop the others."""
    with SessionLocal() as db:
        closed = close_expired_sessions(db, time_now())
        for session_id in closed:
            ingest(db, embedder, SessionSource(session_id))
        return closed


def ingest_in_own_session(embedder: Embedder, source: IngestionSource) -> None:
    """Run ingest() with a new database session (spec 005 plan section 5.3).

    Runs in a worker thread (asyncio.to_thread, or a plain-def endpoint), and a SQLAlchemy
    Session must not be shared across threads, so it opens its own instead of using the
    request's. The caller commits the batch or the close first, so this session sees it.
    """
    with SessionLocal() as db:   # closed when the "with" ends (spec 003 AC-5.2)
        ingest(db, embedder, source)

def load_iwords(db:Session):
    global IWORDS_CACHE
    new_words = [word.word for word in db.query(IWord).all()]
    print(f"new words: {new_words}")
    with IWORDS_LOCK: #evitamos que una transcripción lea la lista cuando alguien la está modificando con addIwords o deleteIwords
        IWORDS_CACHE = new_words

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) 
path_swagger = os.path.join(BASE_DIR, "swagger-ui")
if not os.path.exists(path_swagger):
    raise RuntimeError(f"No se encontró la carpeta {path_swagger}")

app.mount("/docs",StaticFiles(directory=path_swagger,html=True))

@app.get("/openapi.json")
def get_openapi():
    return app.openapi()

NON_WAV_DETAIL = "Only .wav files are allowed"   # /upload and /broadcast (spec 004 AC-4.2)


def new_session_id(username: str) -> str:
    """A new real-time session id, "<random>#<username>" (format kept, spec 005 plan
    section 4.2). A repeated id is caught by the unique constraint on rt_session."""
    return str(random.randint(1,1000000000000)) + "#" + username

#carpeta donde almacenar el audio RT
RT_DIR = "./temp_audio_RT"
os.makedirs(RT_DIR, exist_ok=True)

#carpeta donde almacenar audio temporalmente
TEMP_DIR = "./temp_audio"
os.makedirs(TEMP_DIR, exist_ok=True)

@app.get("/crearRTsession")
def create_rt_session(user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Opens a real-time session: one rt_session row (spec 005 AC-2.1). A plain def,
    because its queries block (FastAPI runs it in a thread)."""
    session_id = new_session_id(user.username)
    db.add(RealTimeSession(session_id=session_id, username=user.username, created_at=time_now()))
    try:
        db.commit()
    except IntegrityError:   # the unique constraint on session_id: the id is taken
        db.rollback()
        raise HTTPException(status_code=400, detail="Session already exists")
    return {"session_id": session_id}


@app.get("/cerrarRTsession")
def close_rt_session(RTsession_id, request: Request, user: User = Depends(require_user),
                     db: Session = Depends(get_db)):
    """Closes the user's open session, ingests it, and returns its text in received order
    (spec 005 AC-2.3, AC-3.2); a closed session gets 409 (plan section 4.2), and so does an
    expired one, which is closed first at its deadline and ingested (AC-2.7). The row lock
    makes a close and a /broadcast of the same session wait for each other.

    A plain def: FastAPI runs it in a worker thread, so the blocking queries and the embeddings
    don't block the event loop, and the ingestion is called directly (no to_thread)."""
    now = time_now()
    session = get_owned_session(db, RTsession_id, user, lock=True)
    if close_if_expired(db, session, now):   # AC-2.7
        db.commit()   # keep the close: the 409 below makes get_db roll back the rest
        ingest_in_own_session(request.app.state.embedder, SessionSource(RTsession_id))
    require_open(session)
    close_session(db, session, now)
    text = full_transcription(db, RTsession_id)
    db.commit()   # also releases the lock
    # After the commit, so the ingestion's own session sees the close. An embedding error
    # marks the session "failed" and the user still gets the text (AC-3.5).
    ingest_in_own_session(request.app.state.embedder, SessionSource(RTsession_id))
    return {"session_id": RTsession_id, "full_transcription": text}


@app.put("/broadcast", description=(
    "Transcribe one chunk of an open real-time session and store it. "
    "Only .wav files (400). At most 2 MB per request (413; 1 MB = 10^6 bytes). "
    "At most 60 minutes of audio per user and UTC day, batch and real-time together (429). "
    "A closed or expired session answers 409."))
async def transcript_chunk(RTsession_id, uploaded_file: UploadFile, iWordDetection: bool,
                           request: Request, user: User = Depends(require_user),
                           db: Session = Depends(get_db)):
    """Transcribes one chunk of an open session and stores it before answering (spec 005
    AC-2.2). Plan section 4.2: lock the session and check it is open, release the lock
    while Whisper runs (seconds), then lock and check again before storing, in case the
    session was closed meanwhile. The queries are short; this stays async because of the
    awaits."""
    received_at = time_now()

    # An HTTPException below ends the request; get_db then closes the session, which rolls
    # back and releases the lock.
    session = get_owned_session(db, RTsession_id, user, lock=True)

    if not uploaded_file.filename.lower().endswith(".wav"):
        raise HTTPException(status_code=400, detail=NON_WAV_DETAIL)
    check_size(uploaded_file, MAX_BROADCAST_BYTES)   # 413 before reading (AC-4.1)

    if close_if_expired(db, session, received_at):   # AC-2.7: close it, ingest it, then 409
        db.commit()   # keep the close: the 409 below makes get_db roll back the rest
        await asyncio.to_thread(ingest_in_own_session, request.app.state.embedder,
                                SessionSource(RTsession_id))
    require_open(session)
    db.commit()   # releases the lock: no lock is held while Whisper runs

    chunk = await uploaded_file.read()
    wav_io = io.BytesIO(chunk)
    try:
        original_audio = AudioSegment.from_file(wav_io, format="wav")
        audio_duration = len(original_audio)   # ms (pydub)
        pcm_audio = original_audio.set_channels(1).set_frame_rate(16000).set_sample_width(2)

        # Export to an in-memory buffer (BytesIO), not to a file yet
        wav_buffer = io.BytesIO()
        pcm_audio.export(wav_buffer, format="wav")
        wav_buffer.seek(0)

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error processing the audio: {str(e)}")

    # 429 before Whisper: a user over the quota costs no transcription (AC-4.2)
    check_quota(db, user.username, audio_duration, received_at)

    temp_name = await save_temp_audio(wav_buffer.getvalue(),RT_DIR)
    # Before the try: if transcription fails, finally still knows which file to delete
    # and the original error is not hidden by an UnboundLocalError (spec 004 AC-4.6).
    temp_path = os.path.join(RT_DIR,temp_name)
    try:
        out = await generar_transcripcion(temp_name,RT_DIR)
    finally:
        os.remove(temp_path)

    # Lock again: if the session was closed while Whisper ran (by its owner or by the
    # sweeper), store nothing (409). No expiry check here: the request arrived before the
    # deadline, and storing it moves the deadline forward.
    session = get_owned_session(db, RTsession_id, user, lock=True)
    require_open(session)
    store_request(db, RTsession_id, received_at=received_at,
                  audio_duration_ms=audio_duration, segments=to_stored_segments(out))
    db.commit()   # stored before answering (AC-2.2); releases the lock

    detected_words = []

    if(iWordDetection):
        with IWORDS_LOCK:
                cached_words = IWORDS_CACHE

        for segment in out:
            for word in cached_words:
                if word in segment["text"].lower():
                    if word not in detected_words:
                        detected_words.append(word)

                    word_row = db.query(IWord).filter_by(word=word).first()
                    if word_row:   # user: the request's user, loaded by require_user
                        # log the detection
                        log = WordDetectionLog(
                            word=word_row.word,
                            detectedAt=datetime.now(),
                            detectedBy=user.username,
                            transcriptionType="broadcast:" + RTsession_id
                        )
                        db.add(log)
                        word_row.lastDetectedAt = datetime.now()
                        word_row.lastDetectedBy = user.username
                        word_row.transcriptionType = "broadcast:" + RTsession_id

        db.commit()   # one commit for the whole loop; get_db closes the session
        return {"session": RTsession_id,"transcripcion": out, "aviso_terminos_detectados": detected_words}


    return {"session": RTsession_id,"transcripcion": out}


async def save_temp_audio(audio_bytes,DIR):
    nombre = str(random.randint(1,10000000000000000000))
    audio = nombre + "temp.wav"
    file_path = os.path.join(DIR, audio)
    with open(file_path,"wb") as w:
        w.write(audio_bytes)
    print(f"Audio guardado en {file_path}")
    return audio


@app.put("/upload", description=(
    "Transcribe one recording, store it and ingest it for search. "
    "Only .wav files (400). At most 30 MB per request (413; 1 MB = 10^6 bytes). "
    "At most 60 minutes of audio per user and UTC day, batch and real-time together (429)."))
async def upload_file(request: Request, uploaded_file: UploadFile, iWordDetection: bool, user: User = Depends(require_user), db: Session = Depends(get_db)):

    received_at = datetime.now(timezone.utc)

    if not uploaded_file.filename.lower().endswith(".wav"):
        raise HTTPException(status_code=400, detail=NON_WAV_DETAIL)
    check_size(uploaded_file, MAX_UPLOAD_BYTES)   # 413 before reading (AC-4.1)

    startTranscription = datetime.now()

    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    global FILE_TRANSCRIPTIONS
    FILE_TRANSCRIPTIONS += 1

    audioFile = await uploaded_file.read()
    wav_io = io.BytesIO(audioFile) # buffer the bytes from the file
    try:
        original_audio = AudioSegment.from_file(wav_io, format="wav")
        audio_duration = len(original_audio)
        pcm_audio = original_audio.set_channels(1).set_frame_rate(16000).set_sample_width(2)

        # Export to an in-memory buffer (BytesIO), not to a file yet
        wav_buffer = io.BytesIO()
        pcm_audio.export(wav_buffer, format="wav")
        wav_buffer.seek(0) # move to the start, so the buffer is read from the beginning

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error processing the audio: {str(e)}")

    params = {
        "channels": pcm_audio.channels,
        "sample_width": pcm_audio.sample_width,
        "frame_rate": pcm_audio.frame_rate,
        "frame_count": len(pcm_audio.get_array_of_samples())
    }

    # 429 before Whisper: a user over the quota costs no transcription (AC-4.2)
    check_quota(db, user.username, audio_duration, received_at)

    temp_name = await save_temp_audio(wav_buffer.getvalue(),TEMP_DIR)
    # Before the try, as in /broadcast (spec 004 AC-4.6).
    temp_path = os.path.join(TEMP_DIR,temp_name)
    try:
        out = await generar_transcripcion(temp_name,TEMP_DIR) # the temp file is deleted below
    finally:
        os.remove(temp_path)

    endTranscription = datetime.now()
    spentTranscripting = endTranscription - startTranscription

    b_transcription = to_stored_segments(out)
    batch_id = store_batch_transcription(db,received_at=received_at,username=user.username,audio_duration_ms=audio_duration,segments=b_transcription)
    # In a thread, so the event loop keeps serving other requests while the model runs
    await asyncio.to_thread(ingest_in_own_session, request.app.state.embedder,
                            BatchSource(batch_id))

    global TIME_SPENT_TRANSCRIPTING
    TIME_SPENT_TRANSCRIPTING = TIME_SPENT_TRANSCRIPTING + spentTranscripting

    if(iWordDetection):
        detected_words = iword_detection(db,out,user)
        return {"filename": uploaded_file.filename, "status": "success", "params": params, "duration": str(timedelta(seconds=int(spentTranscripting.total_seconds()))), "batch_id": batch_id, "transcription": out, "aviso_terminos_detectados": detected_words}

    return {"filename": uploaded_file.filename, "status": "success", "params": params, "duration": str(timedelta(seconds=int(spentTranscripting.total_seconds()))), "batch_id": batch_id, "transcription": out}


class SourceOut(BaseModel):
    """One source in GET /transcriptions (spec 006 AC-8.1, plan section 7). `closed_at` is
    always present (null for batches and open sessions); `username` only in an admin's list,
    the same rule as /ask's citations."""
    type: Literal["batch", "session"]
    id: str
    created_at: datetime
    duration_ms: int
    closed_at: datetime | None
    ingestion_status: str
    username: str | None = None


def as_utc(moment: datetime | None) -> datetime | None:
    """The database returns timestamptz in its session time zone; the API always answers
    in UTC, so the JSON ends in "Z" whatever that setting is."""
    return None if moment is None else moment.astimezone(timezone.utc)


def list_sources(db: Session, user: User) -> list[dict]:
    """The user's batches and sessions, newest first; every user's, with the owner, for an
    admin (spec 006 AC-8.1). Two queries merged in Python (plan section 7): the two tables
    have different columns, and a user has a few dozen sources at most."""
    batches = db.query(BatchTranscription.batch_id, BatchTranscription.received_at,
                       BatchTranscription.audio_duration_ms,
                       BatchTranscription.ingestion_status, BatchTranscription.username)
    # Outer join: an open session with no /broadcast yet has no rows to sum, and is still
    # listed, with duration 0. Grouping by the primary key lets Postgres select the
    # session's other columns.
    sessions = (db.query(RealTimeSession.session_id, RealTimeSession.created_at,
                         func.coalesce(func.sum(RealTimeTranscription.audio_duration_ms), 0),
                         RealTimeSession.ingestion_status, RealTimeSession.username,
                         RealTimeSession.closed_at)
                .outerjoin(RealTimeTranscription,
                           RealTimeTranscription.session_id == RealTimeSession.session_id)
                .group_by(RealTimeSession.id))
    if not user.is_admin:   # the owner filter, in SQL (constitution section 5, Ownership)
        batches = batches.filter(BatchTranscription.username == user.username)
        sessions = sessions.filter(RealTimeSession.username == user.username)

    sources = [{"type": "batch", "id": batch_id, "created_at": as_utc(created_at),
                "duration_ms": duration_ms, "closed_at": None, "ingestion_status": status,
                "username": username}
               for batch_id, created_at, duration_ms, status, username in batches]
    sources += [{"type": "session", "id": session_id, "created_at": as_utc(created_at),
                 "duration_ms": duration_ms, "closed_at": as_utc(closed_at),
                 "ingestion_status": status, "username": username}
                for session_id, created_at, duration_ms, status, username, closed_at in sessions]
    if not user.is_admin:
        for source in sources:
            del source["username"]
    return sorted(sources, key=lambda source: source["created_at"], reverse=True)


@app.get("/transcriptions", response_model=list[SourceOut], response_model_exclude_unset=True,
         description=(
    "List your transcriptions: batches (/upload) and real-time sessions, newest first, "
    "with their ingestion status. Admins get every user's, with the owner. "
    "The ids are the ones /ask cites."))
def get_transcriptions(user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Spec 006 R8. A plain def: the queries block, so FastAPI runs it in a thread.
    exclude_unset keeps `username` out of a user's list (it is never set there) while
    keeping `closed_at: null`, which is always set."""
    return list_sources(db, user)


class AskRequest(BaseModel):
    """JSON body of /ask (spec 006 AC-3.1, AC-3.2). In the body, not the URL, so questions
    don't end up in access logs. Pydantic trims the spaces first and then checks the length,
    so a blank question is an empty one."""
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                               max_length=500)]


@app.post("/ask", response_model=AskResponse, response_model_exclude_none=True, description=(
    "Ask a question about your recordings. Every statement of the answer cites the fragments "
    "it comes from, with their source and time; if the recordings don't hold the answer, "
    "`answered` is false. Admins ask about every user's recordings. "
    "Sends your question and the retrieved transcript fragments to Anthropic (Claude Haiku "
    "5.5) to write the answer. Audio and embeddings never leave the server. "
    "At most 500 characters (422). At most 100 questions per user and UTC day (429). "
    "No LLM configured: 503; the LLM fails: 502; it takes too long: 504."))
def ask(body: AskRequest, request: Request, user: User = Depends(require_user),
        db: Session = Depends(get_db)):
    """Spec 006 R3. A plain def: the embedding, the search and the LLM call all block, so
    FastAPI runs it in a thread and the event loop keeps serving others. exclude_none keeps
    `username` out of a normal user's citations."""
    return ask_question(db, request.app.state.embedder, request.app.state.answer_generator,
                        user, body.question, time_now())


# Read once: available_timezones() looks through the time zone files every time.
TIME_ZONES = available_timezones()


def check_time_zone(name: str) -> str:
    """Accept only a known IANA name. ValueError becomes a 422. It also keeps a path such as
    "../x" away from ZoneInfo, which looks for a file with that name."""
    if name not in TIME_ZONES:
        raise ValueError("unknown time zone: use an IANA name such as Europe/Madrid")
    return name


class AgentRequest(AskRequest):
    """JSON body of /agent (spec 007 AC-1.2): the question, with the rules of /ask, and the time
    zone in which "today" and "last Tuesday" are read."""
    time_zone: Annotated[str, AfterValidator(check_time_zone)] = "Europe/Madrid"


@app.post("/agent", response_model=AgentResponse, description=(
    "Ask a question about your recordings that can also name a day, such as \"What did they say "
    "about the budget last Tuesday?\", or be about the recordings themselves, such as \"How many "
    "did I upload last week?\". An agent decides what to search and what to count, with up to 4 "
    "calls to its two tools, which only read. Every statement of the answer cites where it comes "
    "from: a fragment, a recording or a query with its totals. `steps` shows the calls it made. If "
    "the recordings don't hold the answer, `answered` is false. Admins ask about every user's "
    "recordings. "
    "Sends your question, the retrieved transcript fragments and the dates, durations, types and "
    "states of your recordings, with today's date in your time zone, to Anthropic (Claude Haiku "
    "5.5). Audio, embeddings, usernames and source ids are not sent. "
    "At most 500 characters, and a known time zone (422). At most 100 questions per user and UTC "
    "day, together with /ask (429). No LLM configured: 503; the LLM fails: 502; it takes too "
    "long, at most 60 seconds in total: 504."))
def agent(body: AgentRequest, request: Request, user: User = Depends(require_user),
          db: Session = Depends(get_db)):
    """Spec 007 R1. A plain def, as /ask: a run blocks for seconds, so FastAPI runs it in a
    thread."""
    return ask_agent(db, request.app.state.embedder, request.app.state.agent_llm, user,
                     body.question, ZoneInfo(body.time_zone), time_now())


def to_stored_segments(out: list[dict]) -> list[dict]:
    """Return the segments as they are stored: start and end as numbers (spec 005 AC-1.1).

    The response keeps Whisper's strings ("2.40"); the database stores floats, so later
    specs can compare and sort times as numbers. Builds a new list: `out` is unchanged.
    """
    return [
        {"start": float(segment["start"]), "end": float(segment["end"]), "text": segment["text"]}
        for segment in out
    ]



def store_batch_transcription(db:Session, *, received_at: datetime, username: str, audio_duration_ms: int, segments: list[dict]) -> str:
    """Store one batch transcription and return its new batch_id (spec 005 AC-1.1).

    Called only after Whisper succeeded, so a failed transcription stores nothing (AC-1.2).
    The batch_id is a random UUID4. `segments` must already be in stored form (see
    to_stored_segments). The new row starts as ingestion_status "pending" with 0 attempts
    (model defaults). Commits, so the batch is saved even if a later step fails.
    """
    b_id = str(uuid.uuid4())
    batch = BatchTranscription(
        batch_id=b_id,
        received_at=received_at,
        username=username,
        audio_duration_ms=audio_duration_ms,
        segments=segments
    )

    db.add(batch)
    db.commit()

    return b_id

def iword_detection(db:Session, out:list[dict], user:User) -> list[str]:
    """Return the important words found in the segments' texts and log each detection.

    Matches the cached IWords (lowercase) inside each segment's text. For each match that
    still exists in the database, adds a WordDetectionLog row and updates the word's
    lastDetectedAt and lastDetectedBy with the requesting user. Each word appears once in
    the returned list, in the order it was first found.
    """
    detected_words = []
    with IWORDS_LOCK:
        cached_words = IWORDS_CACHE

    for segment in out:
        for word in cached_words:
            if word in segment["text"].lower():
                if word not in detected_words:
                    detected_words.append(word)

                word_row = db.query(IWord).filter_by(word=word).first()
                if word_row:   # user: the request's user, loaded by require_user
                    # log the detection
                    log = WordDetectionLog(
                        word=word_row.word,
                        detectedAt=datetime.now(),
                        detectedBy=user.username
                    )
                    db.add(log)
                    word_row.lastDetectedAt = datetime.now()
                    word_row.lastDetectedBy = user.username

    db.commit()   # one commit for the whole loop; get_db closes the session
    return detected_words
    
def transcription_worker(model):
    while True:
        task = transcription_queue.get()
        if task is None:
            break  # Salir si la cola cierra
        path_archivo, response_queue = task  # Extraer datos

        #with torch.cuda.stream(stream): Asegurar flujo CUDA separado
        # language=None: Whisper detects the language of each file (spec 006 T3b, ADR 0009).
        result = model.transcribe(path_archivo,verbose=False,language=None)
        #print(result)
        content_w_timestamps = []
        for segment in result["segments"]:
            #print(f"\n {segment}")
            if es_segmento_valido(segment):
                
                content_w_timestamps.append({
                    "start": f"{segment['start']:.2f}",
                    "end": f"{segment['end']:.2f}",
                    "text": segment['text'].strip()
                })
            else:
                content_w_timestamps.append({
                    "start": f"{segment['start']:.2f}",
                    "end": f"{segment['end']:.2f}",
                    "text": '...'
                })
                    
        response_queue.put(content_w_timestamps)  # Enviar resultado de vuelta
        transcription_queue.task_done()

def es_segmento_valido(segment):
    return (
        segment["no_speech_prob"] < 0.6 and
        segment["avg_logprob"] > -1.0 and
        0.4 <= segment["compression_ratio"] <= 2.4
    )


async def generar_transcripcion(nombre,input_dir):

    path_archivo = os.path.join(input_dir,nombre)
    response_queue = Queue()
    transcription_queue.put((path_archivo, response_queue))

    # Esperar el resultado sin bloquear FastAPI
    result = await asyncio.to_thread(response_queue.get)
    return result
    

class RegisterRequest(BaseModel):
    """JSON body of /register. Credentials travel in the body, never in the query string
    (constitution section 5). There is no is_admin field: Pydantic ignores fields the model
    doesn't declare, so an is_admin=true sent by a client never reaches User (AC-7.4)."""
    username: str
    password: str

@app.post("/register")
def register(body: RegisterRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Admin only (spec 003 AC-7.1, AC-7.2): creates a normal user. is_admin is left to the
    database default, false (AC-7.4); only the create-admin script makes admins."""
    name, password = body.username, body.password

    existing = db.query(User).filter_by(username = name).first()

    if existing:
        raise HTTPException(
            status_code=400,
            detail="Already existing user"
        )

    hashed = hash_password(password)

    new_user = User(username = name, password = hashed)
    db.add(new_user)
    db.commit()

    return {"message": "Usuario creado", "id": new_user.id}


# A valid bcrypt hash that matches no real password, built once at import. /login checks the
# password against it when the username doesn't exist, so both failures cost one bcrypt
# check and take about as long (spec 003 AC-1.9, plan section 2.4).
DUMMY_HASH = hash_password("no user has this password")

@app.post("/login")
async def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    """Reads username and password from a form body (spec 003 AC-3.3), the OAuth2 password
    flow that Swagger's "Authorize" button uses. Unknown user and wrong password get the
    same 401 (AC-1.9)."""
    global QUERIES_RECEIVED, CONNECTED_CLIENTS
    QUERIES_RECEIVED += 1

    user = db.query(User).filter_by(username=form_data.username).first()

    # verify_password always runs, against the dummy hash if there is no such user.
    password_ok = verify_password(form_data.password, user.password if user else DUMMY_HASH)
    if user is None or not password_ok:
        raise HTTPException(
            status_code=401,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    string_rtoken, refresh_token = create_refresh_token(user.id)   # new family, 24 h (AC-1.1)
    db.add(refresh_token)
    db.commit()

    CONNECTED_CLIENTS += 1
    return {
        "access_token": create_access_token(user.username),
        "token_type": "bearer",
        "refresh_token": string_rtoken,
    }

@app.post("/refresh")
def refresh(refresh_token: str = Body(..., embed=True), db: Session = Depends(get_db)):
    """Swaps a valid refresh token for a new access token and a new refresh token
    (rotation, spec 003 AC-1.7). The token comes in a JSON body {"refresh_token": "..."}
    (embed=True), not in the Authorization header: the client calls this when its access
    token has expired, so no access token is needed. A plain def, because its queries
    block (FastAPI runs it in a thread)."""
    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    token = check_refresh_token(refresh_token, db)

    # Revoke the old row and insert the new one in one commit: both happen or neither.
    # token was loaded by the query, so it is already in the session (no db.add needed).
    token.revoked_at = datetime.now(timezone.utc)
    string_rtoken, new_rtoken = create_refresh_token(token.user_id, token.family_id, token.expires_at)
    db.add(new_rtoken)
    db.commit()

    user = db.get(User, token.user_id)
    return {
        "access_token": create_access_token(user.username),
        "token_type": "bearer",
        "refresh_token": string_rtoken,
    }

@app.post("/logout")
def logout(user: User = Depends(require_user), refresh_token: str = Body(..., embed=True),
           db: Session = Depends(get_db)):
    """Ends the user's login (spec 003 AC-1.5): revokes every refresh token of its family,
    so the revocation lives in the database and survives a restart. This also covers a
    thief who rotated the token first: the token the thief got is in the same family
    (AC-1.10). Needs the access token too (require_user), and only the owner's refresh
    token is accepted. The access token is not revoked; it runs out within 30 minutes.
    A plain def, because its queries block."""
    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    token = check_logout(refresh_token, db, user)
    revoke_family(db, token.family_id)
    return {"message": "logout completed"}

@app.get("/appstatus")
async def requestAppStatus(admin: User = Depends(require_admin)):   # admin only (spec 003 R7)

    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    current_time = datetime.now()
    uptime = current_time - server_start_time
    print(uptime)
    uptime_str = str(timedelta(seconds=int(uptime.total_seconds())))

    return {
        "uptime": uptime_str,
        "whisper_version": WHISPER_VERSION,
        "connected_clients": CONNECTED_CLIENTS
    }

@app.get("/hoststatus")
async def requestHostStatus(admin: User = Depends(require_admin)):   # admin only (spec 003 R7)

    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    cpu = psutil.cpu_percent()
    ram = psutil.virtual_memory().percent

    # Spec 004 R5: without CUDA, every GPU value is None (Q3); one return, so both cases
    # have the same keys (Q8, plan section 2.8). Rounding only here: None / 1e9 fails.
    if torch.cuda.is_available():
        device = torch.cuda.current_device()
        total_mem = round(torch.cuda.get_device_properties(0).total_memory / 1e9, 2)
        reserved = torch.cuda.memory_reserved(0)    # reserved by PyTorch
        allocated = torch.cuda.memory_allocated(0)  # in use by PyTorch
        reserved_mem = round(reserved / 1e9, 2)
        allocated_mem = round(allocated / 1e9, 2)
        free_mem = round((reserved - allocated) / 1e9, 2)
        result = subprocess.run(
            ["nvidia-smi", "--id=0", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True,
        )
        temperature = int(result.stdout.strip())
    else:
        device = total_mem = reserved_mem = allocated_mem = free_mem = temperature = None

    return {
        "cpu_percent": cpu,
        "ram_percent": ram,
        "gpu_device": device,
        "gpu_total_mem_gb": total_mem,
        "gpu_reserved_mem_gb": reserved_mem,
        "gpu_torch_mem_gb": allocated_mem,
        "gpu_free_mem_gb": free_mem,
        "gpu_temp_c": temperature,
    }

@app.get("/appstatistics")
async def requestAppStatistics(admin: User = Depends(require_admin)):   # admin only (spec 003 R7)

    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    return {
        "total_queries": QUERIES_RECEIVED,
        "file_transcriptions": FILE_TRANSCRIPTIONS,
        "transcribing_time": str(timedelta(seconds=int(TIME_SPENT_TRANSCRIPTING.total_seconds())))
    }

@app.post("/addIWordsCsv")
async def addIWords(uploaded_file: UploadFile, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Admin only (spec 003 AC-7.1, AC-7.2)."""

    if not uploaded_file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="csv file required")
    
    iwords = await uploaded_file.read()
    iwordsDecoded = iwords.decode("utf-8")  #Pasamos a String
    csv_reader = csv.reader(StringIO(iwordsDecoded),delimiter=',')

    added = []

    for row in csv_reader:
        for word in row:
            iword = word.strip().lower()
            existing = db.query(IWord).filter_by(word = iword).first()
            if not existing:
                new_iword = IWord(word = iword)
                db.add(new_iword)
                added.append(iword)
    db.commit()

    load_iwords(db)

    if added == []:
        return {"add": uploaded_file.filename, "status": "failed", "detail": "all words already in database"}
    else:
        return{"add": uploaded_file.filename, "status": "success","added words": added}

@app.post("/deleteIWordsCsv")
async def deleteIWords(deleteAll: int,uploaded_file: UploadFile, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Admin only (spec 003 AC-7.1, AC-7.2)."""

    if deleteAll == 1:

        db.query(IWord).delete()
        db.commit()
        load_iwords(db)

        is_empty = db.query(IWord).count() == 0
        if not is_empty:
            return{"delete": "all", "status": "failed", "detail": "Error trying to delete table IWord contents"}
        else:
            return{"delete": "all","status":"success"}
        
    elif deleteAll == 0:
        if not uploaded_file.filename.lower().endswith(".csv"):
            raise HTTPException(status_code=400, detail="csv file required")
    
        iwords = await uploaded_file.read()
        iwordsDecoded = iwords.decode("utf-8")  #Pasamos a String
        csv_reader = csv.reader(StringIO(iwordsDecoded),delimiter=',')

        deleted = []

        for row in csv_reader:
            for word in row:
                iword = word.strip().lower()
                existing = db.query(IWord).filter_by(word = iword).first()
                if existing:
                    db.delete(existing)
                    deleted.append(iword)
        db.commit()

        load_iwords(db)
        if deleted == []:
            return {"delete": uploaded_file.filename, "status": "failed", "detail": "all words already deleted or not added yet."}
        else:
            return{"delete": uploaded_file.filename, "status": "success","deleted words": deleted}









    

    
    

        