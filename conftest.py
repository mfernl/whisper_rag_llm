# conftest.py (repo root)
# pytest loads this file before any test, so every fixture defined here can be used
# by any test file without importing it (spec 002 T6, AC-5.1 and AC-5.2).
# It lives in the repo root so Path(__file__).parent is the folder with alembic.ini.
#
# How it works:
#
#   pg_engine (scope="session", runs ONCE per pytest run)
#     1. start a throwaway pgvector container  ~ the "db" service of compose.yaml,
#        but with no volume, and a random host port:
#             127.0.0.1:<random>  ->  container:5432
#     2. point the app's settings (POSTGRES_*) at it with MonkeyPatch.context()
#     3. reset database._engine, so get_engine() builds a NEW engine from those settings
#     4. alembic upgrade head: alembic/env.py also calls get_engine(),
#        so the app, Alembic and the tests all use the SAME container URL
#     5. yield the engine -> the tests run
#     6. teardown: put the settings back, dispose the engine, stop and delete the container
#        (errors here -> warning, not a failure)
#   Docker off -> ERROR "Docker is needed..." (pytest.fail), never SKIPPED (AC-5.2).
#
#   db_session (function scope, runs once PER TEST)
#     connection -> BEGIN -> Session bound to that connection -> test -> ROLLBACK
#     so every test starts with empty tables.
#
#   Why get_engine() and not a URL of my own: get_engine() has no database written in it,
#   it builds whatever URL the POSTGRES_* settings describe (dev .env or this container).
#
#   whisper_model (scope="session")  loads Whisper tiny ONCE per run (spec 004 T4)
#   transcribing_client (per test)   like api_client, but lifespan runs: it gets
#                                    whisper_model and starts the worker thread

import pytest
from testcontainers.community.postgres import PostgresContainer
from alembic import command
from alembic.config import Config
from app import database
from app import config as app_config   # "config" is the Alembic Config inside pg_engine
from sqlalchemy.orm import sessionmaker
from pathlib import Path
from docker.errors import DockerException
import warnings
from app.llm import GeneratedAnswer, LLMAnswer, LLMProviderError
from app.models import User, RealTimeSession, BatchTranscription
from app.security import hash_password
from evaluation.judge import Score
from evaluation.quality import Job, calls_for
from fastapi.testclient import TestClient
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np
from datetime import datetime, timezone
from langchain_core.messages import AIMessage

# The repo root (this file's folder). Tests build file paths from it, so they work
# from any working directory, on Windows and on Linux (spec 004 AC-3.1).
REPO_ROOT = Path(__file__).resolve().parent


@pytest.fixture(scope="session")
def whisper_model():
    """Supports spec 004 R4: the real Whisper model, loaded once per pytest run.

    Session scope because loading takes seconds and every test that transcribes needs
    it. It calls the app's own load_whisper_model(), so the name, the device and the
    folder (WHISPER_CACHE_DIR, spec 004 AC-3.2) come from one place. On Windows the
    variable is optional: without it, the default /user_home/.cache/whisper becomes
    C:/user_home/.cache/whisper, and Whisper downloads the model there on the first run.
    """
    # Imported here, not at the top: tests that don't transcribe don't need the app.
    import app.main as main

    return main.load_whisper_model()


# Starts the test database, migrates it and gives the tests an engine pointing at it.
@pytest.fixture(scope="session")
def pg_engine():
    # The same values go to BOTH sides: the container CREATES this account and database
    # on its first start, and get_engine() LOGS IN with them. Passing them explicitly
    # stops PostgresContainer from reading my shell's POSTGRES_PASSWORD / POSTGRES_DB.
    puser = 'Ivern'
    ppwsd = 'mawOfMalmortius'
    pdb = 'rift'

    # 1) Docker check (AC-5.2). Creating PostgresContainer already connects to the Docker
    #    daemon (DockerClient() in testcontainers' __init__), so THIS is the line that fails
    #    when Docker is off. Only this line is in the try: any other DockerException
    #    (e.g. the image can't be pulled) must keep its own message.
    try:
        pg = PostgresContainer('pgvector/pgvector:0.8.7-pg18-bookworm',
                               username=puser,
                               password=ppwsd,
                               dbname=pdb)
    except DockerException as e:
        # pytest.fail -> ERROR with my message, never SKIPPED. pytrace=False hides the traceback.
        pytest.fail(f"Docker is needed for the database tests: start Docker Desktop. ({e})",
                    pytrace=False)

    # 2) Setup + tests + teardown. Setup errors (migration, login, image...) are NOT caught:
    #    pytest shows them as they are. The finally always cleans up, even if setup failed.
    engine = None
    try:
        pg.start()
        # MonkeyPatch.context() and not the monkeypatch fixture: that one is function-scoped,
        # and a session fixture can't use it (ScopeMismatch). Everything set here is undone
        # when the "with" ends, so the yield must stay inside it.
        with pytest.MonkeyPatch.context() as mp:

            mp.setenv('POSTGRES_USERNAME', puser)
            mp.setenv('POSTGRES_PASSWORD', ppwsd)
            mp.setenv('POSTGRES_DB', pdb)
            mp.setenv('POSTGRES_HOST', pg.get_container_host_ip())

            # I give the port INSIDE the container (Postgres always listens on 5432)
            # and get back the random HOST port Docker mapped it to. setenv needs a str.
            port = str(pg.get_exposed_port(5432))
            mp.setenv('POSTGRES_PORT', port)

            mp.setattr(database, "_engine", None) # Reset engine to create a new one using the test credentials

            # JWT signing key for the API tests (spec 003 R2). Not a real secret: it only
            # signs tokens inside this test run. Reset the cache so this value is the one used.
            mp.setenv('SECRET_KEY', 'test-signing-key-' + '0' * 32)
            mp.setattr(app_config, "_secret_key", None)

            engine = database.get_engine()

            # Same as "alembic upgrade head" in cmd. No set_main_option here: env.py takes the
            # URL from get_engine(), which already points at the container.
            config = Config(REPO_ROOT / "alembic.ini")
            command.upgrade(config, "head")

            yield engine                      # the tests run here

    finally:
        # 3) Teardown. A failure here can't change any test result (they already ran),
        #    so it's reported as a warning in pytest's "warnings summary" (visible without -s)
        #    instead of hiding a setup error or turning a green run red.
        try:
            if engine is not None:
                engine.dispose()              # close the pool before the container stops
            pg.stop()                         # remove the container (what the "with" did before)
        except Exception as exc:
            warnings.warn(f"Teardown of the test database failed: {exc!r}")

# Gives each test its own session inside a transaction that is always rolled back,
# so no test sees the data of another test (function scope = once per test).
@pytest.fixture
def db_session(pg_engine):
    connection = pg_engine.connect()
    transaction = connection.begin()          # outer transaction, owned by the fixture
    Session = sessionmaker()                  # create session class
    session = Session(bind=connection, join_transaction_mode="create_savepoint") 
    # "create_savepoint"  indicates that new SAVEPOINTs should 
    # be created in order to implement BEGIN/COMMIT/ROLLBACK for the Session
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()                # throw away everything the test wrote
        connection.close()

@pytest.fixture(scope="function")
def user(db_session):
     user1 = User(username="articuno", password=hash_password("12345"))
     db_session.add(user1)
     db_session.commit()
     return user1

@pytest.fixture
def other_user(db_session):
    """Supports spec 003 AC-3.5 and spec 005 AC-2.4: a second user, "zapdos", to try
    someone else's session. In conftest.py because test_auth.py and test_sessions.py
    both use it."""
    zapdos = User(username="zapdos", password=hash_password("54321"))
    db_session.add(zapdos)
    db_session.commit()
    return zapdos

@pytest.fixture
def user_headers(user):
    """Supports spec 004 R4 and spec 005 R2: the Authorization header of the `user` fixture
    (articuno). The token is signed directly, not obtained through /login, so this fixture
    needs no client and works with api_client and transcribing_client alike. /login itself
    is tested in test_auth.py (spec 003). In conftest.py so every test file can use it."""
    from app.auth import create_access_token
    from tests.helpers import bearer
    return bearer(create_access_token(user.username))

@pytest.fixture
def admin(db_session):
    """Supports spec 003 AC-3.4, AC-7.1, AC-7.2 and spec 004 AC-4.5: an admin, "lugia",
    stored as the create-admin script stores one (a users row with is_admin true,
    ADR 0004)."""
    lugia = User(username="lugia", password=hash_password("admin123"), is_admin=True)
    db_session.add(lugia)
    db_session.commit()
    return lugia

@pytest.fixture(scope="function")
def rt(db_session, user):
    rtses = RealTimeSession(session_id = "articuno#12", username = user.username)
    db_session.add(rtses)
    db_session.commit()
    return rtses

@pytest.fixture(scope="function")
def btch(db_session, user):
    # Spec 005 model: no context (AC-1.4); received_at, audio_duration_ms and segments are
    # not null. Fixed values: no test of spec 001 reads them.
    batch = BatchTranscription(batch_id = "articuno#B1", username = user.username,
                               received_at = datetime(2026, 12, 17, tzinfo=timezone.utc),
                               audio_duration_ms = 1000, segments = [])
    db_session.add(batch)
    db_session.commit()
    return batch

@pytest.fixture(scope="function")
def envCred(monkeypatch):
    monkeypatch.setattr(database, "_engine", None)

    monkeypatch.setenv('POSTGRES_USERNAME', 'test')
    monkeypatch.setenv('POSTGRES_PASSWORD', 'test')
    monkeypatch.setenv('POSTGRES_DB', 'test')


# Gives a test an HTTP client whose endpoints use the test's db_session (spec 003 R6,
# plan section 2.7), so the API sees the rows the fixtures created and the rollback
# in db_session throws away whatever the API wrote.
@pytest.fixture
def api_client(db_session):
    # Imported here, not at the top: tests that don't use the API don't need the whole app
    # (Whisper itself is only loaded by lifespan, which this client never runs).
    from app.main import app
    from app.database import get_db

    # Same shape as get_db (a generator), but no close(): db_session owns the session.
    def override_get_db():
        yield db_session

    # Key = the original function, value = its replacement (no parentheses on either side).
    app.dependency_overrides[get_db] = override_get_db
    try:
        # No "with": lifespan doesn't run, so no seeding on the dev database
        # and no Whisper load per test.
        yield TestClient(app)
    finally:
        # app is shared by every test: don't leak the override into the next one.
        app.dependency_overrides = {}



# Like api_client, but lifespan RUNS (spec 004 plan section 2.5): the app gets the
# session's Whisper model and starts the transcription worker, so /upload and
# /broadcast really transcribe.
@pytest.fixture
def transcribing_client(db_session, whisper_model, monkeypatch, fake_embedder,
                        ingestion_on_test_db):
    """Supports spec 004 R4: an HTTP client on the test database whose app has the
    Whisper model and a running worker. Teardown stops the worker (lifespan's shutdown)
    and monkeypatch puts back every global changed here. The embedder is the fake
    (spec 005), so the embedding model is not loaded for every test, and /upload's ingestion works
    on the test database (ingestion_on_test_db)."""
    import app.main as main
    from app.database import get_db

    # lifespan looks up main.load_whisper_model when it runs, so it gets this lambda:
    # the session's model, instead of loading Whisper again for every test.
    monkeypatch.setattr(main, "load_whisper_model", lambda: whisper_model)

    # lifespan's load_iwords() REPLACES the global IWORDS_CACHE; monkeypatch puts the
    # original back at teardown, so no test leaks its cache into the next one.
    monkeypatch.setattr(main, "IWORDS_CACHE", [])

    # Real-time sessions live in the database since spec 005 T6, so db_session's rollback
    # throws them away: nothing to reset here.

    # The sweeper (spec 005 T7) would use db_session's connection from another thread,
    # at the same time as the requests: off. tests/test_sessions.py tests it.
    monkeypatch.setattr(main, "sweep_once", lambda embedder: [])

    # Same as api_client: the endpoints use the test's db_session.
    def override_get_db():
        yield db_session

    main.app.dependency_overrides[get_db] = override_get_db
    try:
        # WITH "with": lifespan runs (model, worker) and its shutdown runs at the end.
        with TestClient(main.app) as client:
            yield client
    finally:
        main.app.dependency_overrides = {}

class FakeEmbedder:
    """Supports spec 005: stands in for the embedding model in tests (no download, fast, predictable)."""

    def __init__(self):
        self.calls = []      # (texts, options) of each encode() call; len() is the call count
        self.fail = False    # a test sets this to True to simulate a failure

    def encode(self, texts, **kwargs):
        self.calls.append((texts, kwargs))
        if self.fail:
            raise RuntimeError("FakeEmbedder.fail is set")
        if not texts:
            return np.array([])   # what the real encode() returns for no texts
        # One vector of 384 numbers per text. shake_256 (unlike hash()) gives the same
        # bytes in every process, so the same text always gets the same vector.
        vectors = []
        for text in texts:
            vectors.append(np.frombuffer(hashlib.shake_256(text.encode()).digest(384), dtype=np.uint8).astype(np.float32))

        vectors = np.array(vectors)
        unitv = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
        return unitv


@pytest.fixture
def fake_embedder(monkeypatch):
    """Supports spec 005 AC-3.6: lifespan gets a FakeEmbedder instead of loading the model,
    and the test gets the same object, to read its calls or set fail."""
    fake = FakeEmbedder()
    # Patched where it is used: app.main did "from app.embeddings import
    # load_embedding_model", so it has its own copy of the name.
    import app.main as main
    monkeypatch.setattr(main, "load_embedding_model", lambda: fake)
    return fake


@pytest.fixture
def ingestion_on_test_db(db_session, monkeypatch):
    """Supports spec 005 T5: code that opens its own SessionLocal() (the ingestion thread
    of /upload, plan section 5.3; also lifespan's load_iwords) gets a session on
    db_session's connection instead of a new connection.
    """
    import app.main as main
    from sqlalchemy.orm import sessionmaker

    # Patched where it is used: app.main did "from app.database import SessionLocal".
    # get_bind() gives back the connection db_session was built on.
    monkeypatch.setattr(main, "SessionLocal", sessionmaker(
        bind=db_session.get_bind(), join_transaction_mode="create_savepoint"))


@pytest.fixture
def read_only_on_test_db(db_session, monkeypatch):
    """Supports spec 007 AC-5.3: read_only_session() opens its session on db_session's
    connection, so it sees the test's rows. Its transaction is then a savepoint, and
    PostgreSQL ends the read-only mode with it (plan section 4.5).

    Don't use db_session, or an object loaded with it, inside the block: its savepoint would
    be inside the read-only one and end with it. In the app each has its own connection."""
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(
        bind=db_session.get_bind(), join_transaction_mode="create_savepoint"))


@pytest.fixture
def app_embedder(fake_embedder, monkeypatch):
    """Supports spec 005 T5: puts the FakeEmbedder on app.state for clients that don't run
    lifespan (which is what normally sets app.state.embedder). raising=False because the
    attribute may not exist yet; monkeypatch removes it again (or puts back the old one)
    at teardown, so no test leaks it into the next."""
    import app.main as main
    monkeypatch.setattr(main.app.state, "embedder", fake_embedder, raising=False)
    return fake_embedder


@pytest.fixture
def ingesting_client(api_client, app_embedder, ingestion_on_test_db):
    """Supports spec 005 T5: api_client whose /upload can ingest: the app has the fake
    embedder, and the ingestion thread's own session works on the test database."""
    return api_client


@pytest.fixture(autouse=True)
def no_llm_key(request, monkeypatch):
    """Supports spec 006 AC-6.4: every test runs without ANTHROPIC_API_KEY, even if the
    developer's terminal has one, so no test can reach (and pay for) the real LLM by
    accident. Only the tests marked live_llm keep it (spec 006 T11)."""
    if "live_llm" not in request.keywords:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


class FakeAnswerGenerator:
    """Supports spec 006: stands in for the LLM in tests (no key, no network, no cost).
    A test sets `answer` to script the reply, or `error` to an LLMTimeout or an
    LLMProviderError to simulate a failure."""

    def __init__(self):
        self.calls = []      # (system, user) of each generate() call
        self.answer = LLMAnswer(answered=False, statements=[])
        self.error = None

    def generate(self, system, user):
        self.calls.append((system, user))
        if self.error is not None:
            raise self.error
        return GeneratedAnswer(self.answer, input_tokens=900, output_tokens=60)


@pytest.fixture
def fake_answer_generator(monkeypatch):
    """Supports spec 006 AC-6.4: puts a FakeAnswerGenerator on app.state, where lifespan
    would put the real one, and gives the test the same object. raising=False as in
    app_embedder."""
    import app.main as main
    fake = FakeAnswerGenerator()
    monkeypatch.setattr(main.app.state, "answer_generator", fake, raising=False)
    return fake


@pytest.fixture
def asking_client(api_client, app_embedder, fake_answer_generator):
    """Supports spec 006 R3 to R6: api_client whose /ask can run: the app has the fake
    embedder and the fake LLM."""
    return api_client


class FakeAgentLLM:
    """Supports spec 007 T5: stands in for the agent's LLM (no key, no network, no cost). It
    plays a script, one reply per next_step(), in the order the test wrote it:

        fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
        fake_agent_llm.will_answer(("It was cut.", ["c1"]))

    `calls` has the messages, allow_tools, timeout and force_tool of each next_step()."""

    def __init__(self):
        self.calls = []
        self._script = []
        self._tool_calls = 0   # to give each tool call its own id

    def will_call(self, *calls):
        """One reply that asks for a tool: (name, arguments). Several pairs are several calls in
        the same reply. The arguments can be wrong on purpose."""
        tool_calls = []
        for name, arguments in calls:
            self._tool_calls += 1
            tool_calls.append({"name": name, "args": arguments, "type": "tool_call",
                               "id": f"toolu_{self._tool_calls}"})
        self._script.append(AIMessage(content="", tool_calls=tool_calls))

    def will_answer(self, *statements):
        """The final answer: (text, labels) pairs. Without any, the LLM doesn't know."""
        self._script.append({"answered": bool(statements), "statements": [
            {"text": text, "citation_ids": labels} for text, labels in statements]})

    def will_fail(self, error):
        """An LLMTimeout or an LLMProviderError instead of a reply."""
        self._script.append(error)

    def next_step(self, messages, *, allow_tools, timeout, force_tool=False):
        # Imported here: app.agent_llm loads torch, and most tests don't need it.
        from app.agent_llm import AgentAnswer, LLMStep

        # A copy: the graph goes on adding messages to its history.
        self.calls.append({"messages": list(messages), "allow_tools": allow_tools,
                           "timeout": timeout, "force_tool": force_tool})
        if not self._script:
            pytest.fail(f"FakeAgentLLM: call number {len(self.calls)} is not in the script")
        reply = self._script.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, AIMessage):
            if not allow_tools:   # what the real adapter does
                raise LLMProviderError("the LLM asked for a tool in the last step")
            return LLMStep(message=reply, answer=None, input_tokens=900, output_tokens=60)
        return LLMStep(message=AIMessage(json.dumps(reply, ensure_ascii=False)),
                       answer=AgentAnswer.model_validate(reply),
                       input_tokens=900, output_tokens=60)


@pytest.fixture
def fake_agent_llm():
    """Supports spec 007 T5: a FakeAgentLLM with an empty script."""
    return FakeAgentLLM()


class FakeJudge:
    """Supports spec 008 T1: stands in for the LLM that scores the answers (no key, no network, no
    RAGAS). It gives `value` to everything, and `calls` has the (metric, sample) of each score().

    For spec 008 T4: with a `budget`, each score sends as many requests as the real judge would.
    `errors` has what to raise instead of a score: {3: error} is the third score()."""

    def __init__(self):
        self.about = {"model": "fake-judge"}
        self.calls = []
        self.value = 1.0
        self.budget = None
        self.errors = {}

    def score(self, metric, sample):
        self.calls.append((metric, sample))
        requests = calls_for(Job("", metric, sample))
        if self.budget is not None:
            for _ in range(requests):
                self.budget.request(lambda: None)
        if len(self.calls) in self.errors:
            raise self.errors[len(self.calls)]
        return Score(value=self.value, calls=requests, input_tokens=100, output_tokens=10)


@pytest.fixture
def fake_judge():
    """Supports spec 008 T1: a FakeJudge that says that everything is right."""
    return FakeJudge()


class FakeLLMServer:
    """A server on this machine that answers like the API of an LLM, to test an adapter with its
    real client. `url` goes in the client's base_url, and `requests` has the body of each request,
    as a dict. Each subclass has a reply() that prepares the next reply in the format of its API.
    """

    def __init__(self):
        self.requests = []
        self._replies = []   # (status, body, delay in seconds)
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                fake.requests.append(json.loads(body))
                status, reply, delay = (fake._replies.pop(0) if fake._replies
                                        else (500, {"error": "no reply was prepared"}, 0))
                time.sleep(delay)
                data = json.dumps(reply).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except ConnectionError:
                    pass   # the client stopped waiting: a timeout test

            def log_message(self, *args):
                pass       # the default one writes every request to the console

        # Port 0: the system picks a free one. Only this machine can connect.
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        # poll_interval: how long stop() can take. The default is half a second per test.
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02},
                         daemon=True).start()

    def stop(self):
        self._server.shutdown()
        self._server.server_close()


class FakeAnthropic(FakeLLMServer):
    """Supports spec 007 T5: answers like Anthropic's API, for the real ChatAnthropic."""

    def reply(self, *content, stop_reason="end_turn", status=200, delay=0):
        """Prepare the next reply: its content blocks, or an error `status`. `delay` is in
        seconds."""
        if status == 200:
            body = {"id": "msg_1", "type": "message", "role": "assistant",
                    "model": "claude-haiku-5-5", "content": list(content),
                    "stop_reason": stop_reason, "stop_sequence": None,
                    "usage": {"input_tokens": 900, "output_tokens": 60}}
        else:
            body = {"type": "error", "error": {"type": "api_error", "message": "boom"}}
        self._replies.append((status, body, delay))


@pytest.fixture
def fake_anthropic():
    """Supports spec 007 T5: a running FakeAnthropic, stopped after the test."""
    server = FakeAnthropic()
    yield server
    server.stop()


class FakeGemini(FakeLLMServer):
    """Supports spec 008 T6: answers like Google's OpenAI-compatible address, to test the judge with
    the real RAGAS metrics and the real openai client."""

    def reply(self, content, finish_reason="stop", status=200, delay=0):
        """Prepare the next reply. `content` is what the model says, as a dict (it becomes JSON) or
        as a text; with an error `status`, it is the message of the error."""
        if status == 200:
            text = content if isinstance(content, str) else json.dumps(content)
            body = {"id": "1", "object": "chat.completion", "created": 1,
                    "model": "gemini-3.5-flash-lite",
                    "choices": [{"index": 0, "finish_reason": finish_reason,
                                 "message": {"role": "assistant", "content": text}}],
                    "usage": {"prompt_tokens": 700, "completion_tokens": 40, "total_tokens": 740}}
        else:
            body = {"error": {"code": status, "message": content}}
        self._replies.append((status, body, delay))


@pytest.fixture
def fake_gemini():
    """Supports spec 008 T6: a running FakeGemini, stopped after the test."""
    server = FakeGemini()
    yield server
    server.stop()
