import asyncio
import importlib
import sys
import threading

import pytest
import whisper
from sqlalchemy import func, select

import app.embeddings as embeddings
import app.main as main
from app.database import SessionLocal
from app.models import IWord, User


class FakeModel:
    """Stands in for the Whisper model: the worker only receives it, and these tests
    send no audio, so it never has to transcribe anything."""


@pytest.fixture
def fake_loader(monkeypatch):
    """Supports spec 003 AC-6.2: replaces load_whisper_model() with a fake that counts
    its calls, so lifespan runs without downloading or loading Whisper."""
    calls = []

    def load():
        calls.append(1)
        return FakeModel()

    monkeypatch.setattr(main, "load_whisper_model", load, raising=False)
    return calls


@pytest.fixture
def iword_rows(pg_engine):
    """Supports spec 003 AC-5.2: two IWords COMMITTED to the test database, because
    lifespan opens its own session (SessionLocal) and can't see a rolled-back
    transaction. Deleted again afterwards, so other tests still start empty."""
    words = ["pikachu", "snorlax"]
    with SessionLocal() as db:
        db.add_all([IWord(word=w) for w in words])
        db.commit()
    try:
        yield words
    finally:
        with SessionLocal() as db:
            db.query(IWord).filter(IWord.word.in_(words)).delete()
            db.commit()


def count_accounts():
    with SessionLocal() as db:
        users = db.scalar(select(func.count()).select_from(User))
        admins = db.scalar(select(func.count()).select_from(User).where(User.is_admin))
    return users, admins


def run_lifespan(inside=lambda: None):
    """Runs the app's startup, calls inside() while the app is "running",
    then runs the shutdown, the same way uvicorn does."""
    async def run():
        async with main.lifespan(main.app):
            inside()
    asyncio.run(run())


class TestImport:

    def test_import_loads_no_model_and_starts_no_thread(self, monkeypatch):
        """Spec 003 AC-6.2: importing app.main neither loads Whisper nor starts the
        worker thread. Both are replaced by functions that fail, and app.main is
        imported again from scratch."""
        def fail_load(*args, **kwargs):
            raise AssertionError("app.main loaded the Whisper model at import")

        def fail_thread(*args, **kwargs):
            raise AssertionError("app.main created a thread at import")

        monkeypatch.setattr(whisper, "load_model", fail_load)
        monkeypatch.setattr(threading, "Thread", fail_thread)   # read by "from threading import Thread"
        import app as app_package
        monkeypatch.delitem(sys.modules, "app.main", raising=False)   # put back afterwards
        # Importing again also points the package attribute app.main at the new copy;
        # record it so monkeypatch puts the original back, or a later "import app.main"
        # gets a copy the FastAPI app doesn't use.
        monkeypatch.setattr(app_package, "main", app_package.main)

        importlib.import_module("app.main")


class TestLifespan:

    def test_startup_creates_no_accounts(self, pg_engine, fake_loader, fake_embedder, iword_rows):
        """Spec 003 AC-5.2: startup creates no user or admin (no seeding), still fills
        the IWords cache from the database, and leaves no connection checked out."""
        before = count_accounts()

        run_lifespan()

        assert count_accounts() == before
        assert sorted(main.IWORDS_CACHE) == sorted(iword_rows)
        assert pg_engine.pool.checkedout() == 0

    def test_startup_loads_model_once_and_shutdown_stops_worker(self, pg_engine, fake_loader, fake_embedder):
        """Spec 003 AC-6.2, spec 005 AC-3.6: startup loads the model once into app.state
        and starts the worker with it, and puts the embedder in app.state; shutdown
        stops the worker."""
        seen = {}

        def inside():
            seen["model"] = main.app.state.model
            seen["worker_alive"] = main.app.state.worker.is_alive()
            seen["embedder"] = main.app.state.embedder

        run_lifespan(inside)

        assert len(fake_loader) == 1
        assert isinstance(seen["model"], FakeModel)
        assert seen["worker_alive"]
        assert not main.app.state.worker.is_alive()
        assert seen["embedder"] is fake_embedder

    def test_logging_is_set_up_before_anything_else(self, monkeypatch):
        """Spec 006 AC-6.5: startup configures the app's logging first, so whatever fails
        after it can already be logged."""
        calls = []

        def fail():
            raise RuntimeError("no database")
        monkeypatch.setattr(main, "configure_logging", lambda: calls.append(1))
        monkeypatch.setattr(main, "get_engine", fail)

        with pytest.raises(RuntimeError, match="no database"):
            run_lifespan()
        assert calls == [1]

    def test_app_starts_without_an_llm_key(self, pg_engine, fake_loader, fake_embedder,
                                           monkeypatch):
        """Spec 006 AC-6.2: the API starts with no ANTHROPIC_API_KEY (conftest.py removes it);
        the generator is None, which /ask answers with 503."""
        monkeypatch.setattr(main.app.state, "answer_generator", "left over", raising=False)
        seen = {}

        run_lifespan(lambda: seen.update(generator=main.app.state.answer_generator))

        assert seen == {"generator": None}

    def test_answer_generator_is_created_once(self, pg_engine, fake_loader, fake_embedder,
                                              monkeypatch):
        """Spec 006 AC-6.4: startup creates the LLM client once and keeps it on app.state,
        where the tests can replace it."""
        calls = []
        generator = object()
        monkeypatch.setattr(main.app.state, "answer_generator", None, raising=False)
        monkeypatch.setattr(main, "load_answer_generator",
                            lambda: calls.append(1) or generator)
        seen = {}

        run_lifespan(lambda: seen.update(generator=main.app.state.answer_generator))

        assert seen == {"generator": generator}
        assert calls == [1]

    def test_app_starts_without_the_llm_of_the_agent(self, pg_engine, fake_loader, fake_embedder,
                                                     monkeypatch):
        """Spec 007 AC-1.5: without a key the API starts too, and /agent has no LLM (503)."""
        monkeypatch.setattr(main.app.state, "agent_llm", "left over", raising=False)
        seen = {}

        run_lifespan(lambda: seen.update(llm=main.app.state.agent_llm))

        assert seen == {"llm": None}

    def test_the_llm_of_the_agent_is_created_once(self, pg_engine, fake_loader, fake_embedder,
                                                  monkeypatch):
        """Spec 007 AC-7.4: startup creates it and keeps it on app.state, where the tests can
        replace it."""
        calls = []
        llm = object()
        monkeypatch.setattr(main.app.state, "agent_llm", None, raising=False)
        monkeypatch.setattr(main, "load_agent_llm", lambda: calls.append(1) or llm)
        seen = {}

        run_lifespan(lambda: seen.update(llm=main.app.state.agent_llm))

        assert seen == {"llm": llm}
        assert calls == [1]


@pytest.fixture
def load_model_calls(monkeypatch):
    """Supports spec 004 AC-3.2: replaces whisper.load_model with a fake that records
    its arguments (model name and keyword arguments), so load_whisper_model() runs
    without downloading the model."""
    calls = []

    def fake_load_model(name, **kwargs):
        calls.append((name, kwargs))
        return FakeModel()

    monkeypatch.setattr(whisper, "load_model", fake_load_model)
    return calls


class TestWhisperCacheDir:

    def test_load_model_uses_env_folder(self, monkeypatch, load_model_calls, tmp_path):
        """Spec 004 AC-3.2: with WHISPER_CACHE_DIR set, load_whisper_model() asks Whisper
        to keep the model in that folder (download_root), so CI and Windows can choose it."""
        monkeypatch.setenv("WHISPER_CACHE_DIR", str(tmp_path))

        main.load_whisper_model()

        assert load_model_calls == [
            (main.LOAD_MODEL, {"device": main.DEVICE, "download_root": str(tmp_path)})
        ]

    def test_load_model_default_folder(self, monkeypatch, load_model_calls):
        """Spec 004 AC-3.2: without WHISPER_CACHE_DIR, the model folder is the one the
        Docker image and the compose volume already use, so they keep working unchanged."""
        monkeypatch.delenv("WHISPER_CACHE_DIR", raising=False)

        main.load_whisper_model()

        assert load_model_calls == [
            (main.LOAD_MODEL, {"device": main.DEVICE, "download_root": "/user_home/.cache/whisper"})
        ]

    def test_model_is_tiny(self, load_model_calls):
        """Spec 004 AC-3.2: the model is Whisper tiny. The CI cache key (whisper-tiny-v1)
        and the 512 MB memory budget (R8) assume it; change them before changing this."""
        main.load_whisper_model()

        assert load_model_calls[0][0] == "tiny"


@pytest.fixture
def sentence_transformer_calls(monkeypatch):
    """Supports spec 005 AC-3.6: replaces SentenceTransformer inside app.embeddings with a
    fake that records its arguments (model name and keyword arguments), so the real
    load_embedding_model() runs without loading or downloading a model."""
    calls = []

    def fake_sentence_transformer(name, **kwargs):
        calls.append((name, kwargs))
        return object()  # no test uses the model, only the recorded call

    # Patched where it is used: app.embeddings did "from sentence_transformers import
    # SentenceTransformer", so it has its own copy of the name.
    monkeypatch.setattr(embeddings, "SentenceTransformer", fake_sentence_transformer)
    return calls


class TestEmbeddingsCacheDir:

    def test_load_embedder_uses_env_folder(self, monkeypatch, tmp_path, sentence_transformer_calls):
        """Spec 005 AC-3.6: with EMBEDDINGS_CACHE_DIR set, load_embedding_model() asks
        sentence-transformers to keep the model in that folder (cache_folder), so CI and
        Windows can choose it."""
        monkeypatch.setenv("EMBEDDINGS_CACHE_DIR", str(tmp_path))

        embeddings.load_embedding_model()

        assert sentence_transformer_calls == [
            ("intfloat/multilingual-e5-small", {"device": "cpu", "cache_folder": str(tmp_path)})
        ]

    def test_load_embedder_default_folder(self, monkeypatch, sentence_transformer_calls):
        """Spec 005 AC-3.6: without EMBEDDINGS_CACHE_DIR, the model is kept next to Whisper's
        model, in the folder the Docker image and the compose volume use."""
        monkeypatch.delenv("EMBEDDINGS_CACHE_DIR", raising=False)

        embeddings.load_embedding_model()

        assert sentence_transformer_calls == [
            ("intfloat/multilingual-e5-small",
             {"device": "cpu", "cache_folder": "/user_home/.cache/embeddings"})
        ]

    def test_model_is_e5_small(self, sentence_transformer_calls):
        """Spec 005 AC-3.6: the model is multilingual-e5-small (ADR 0009; 384 numbers per
        vector). The CI cache key (multilingual-e5-small-v1) and the size of the stored
        vectors assume it; change them before changing this."""
        embeddings.load_embedding_model()

        assert sentence_transformer_calls[0][0] == "intfloat/multilingual-e5-small"
