import logging
import os


def configure_logging() -> None:
    """Print the app's log lines, INFO included (spec 006 AC-6.5). Called first by lifespan.

    uvicorn configures only its own loggers. Without this, Python's fallback prints only
    warnings and above, so the INFO line of each /ask would be lost. Every module logs as
    "app.<module>", a child of "app", so one handler here serves them all. Calling it again
    adds no second handler.
    """
    logger = logging.getLogger("app")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.StreamHandler()   # stderr, like uvicorn's
        handler.setFormatter(logging.Formatter("%(levelname)s: %(name)s: %(message)s"))
        logger.addHandler(handler)


# Read lazily, like get_engine() in app/database.py: nothing happens at import time,
# so importing the app (or a test) never needs the key, and a missing key is reported
# when the app starts (lifespan calls get_secret_key() first).
_secret_key = None

# HS256 needs a key at least as long as its hash output, 256 bits (RFC 7518 section 3.2).
# 32 characters is that minimum for a random key; `secrets.token_hex(32)` gives 64.
MIN_SECRET_KEY_LENGTH = 32


def get_secret_key() -> str:
    """Return the JWT signing key from the SECRET_KEY environment variable (spec 003 R2).

    Read on the first call and cached afterwards, so every token in this process is
    signed and verified with the same key, and tokens survive a restart as long as
    SECRET_KEY doesn't change.
    """
    global _secret_key
    if _secret_key is None:
        key = os.getenv("SECRET_KEY")
        if not key:
            raise RuntimeError("[ERR]: JWT signing key (SECRET_KEY) not found in .env file")
        if len(key) < MIN_SECRET_KEY_LENGTH:
            raise RuntimeError(
                f"[ERR]: JWT signing key (SECRET_KEY) must be at least {MIN_SECRET_KEY_LENGTH} characters"
            )
        _secret_key = key
    return _secret_key


# The folder the Docker image and the compose volume use for the model.
DEFAULT_WHISPER_CACHE_DIR = "/user_home/.cache/whisper"


def get_whisper_cache_dir() -> str:
    """Return the folder where Whisper keeps its model (spec 004 AC-3.2).

    WHISPER_CACHE_DIR if set (CI, Windows), else the image's folder. A default is fine
    here, unlike SECRET_KEY: the folder is not a secret. Not cached: it is read once,
    at startup, so there is nothing to keep consistent between calls.
    """
    return os.getenv("WHISPER_CACHE_DIR", DEFAULT_WHISPER_CACHE_DIR)


DEFAULT_EMBEDDINGS_CACHE_DIR = "/user_home/.cache/embeddings"

def get_embeddings_cache_dir() -> str:
    """Return the folder where the embedding model is kept (spec 005 AC-3.6).

    EMBEDDINGS_CACHE_DIR if set (CI, Windows), else the image's folder. A default is fine
    here, unlike SECRET_KEY: the folder is not a secret. Not cached: it is read once,
    at startup, so there is nothing to keep consistent between calls.
    """
    return os.getenv("EMBEDDINGS_CACHE_DIR", DEFAULT_EMBEDDINGS_CACHE_DIR)


# The model of constitution section 1 (ADR 0008).
DEFAULT_LLM_MODEL = "claude-haiku-5-5"


def get_llm_model() -> str:
    """Return the id of the LLM that answers /ask (spec 006 AC-6.1): LLM_MODEL if set, else
    the constitution's model. Not a secret, so a default is fine; read once, at startup."""
    return os.getenv("LLM_MODEL", DEFAULT_LLM_MODEL)
