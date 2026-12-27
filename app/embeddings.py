"""Text embeddings for ingestion and /ask: load the model once and turn texts into vectors.

The model is loaded once at startup by lifespan and kept in app.state.embedder
(AC-3.6). The rest of the app depends on the Embedder protocol, not on
sentence-transformers, so tests can pass a fake (conftest.py, fake_embedder).
"""
from typing import Protocol

import numpy as np
from sentence_transformers import SentenceTransformer

from app.config import get_embeddings_cache_dir

# Chosen by the retrieval evaluation (spec 006 T3, ADR 0009): multilingual, 384 numbers.
EMBEDDING_MODEL = "intfloat/multilingual-e5-small"
# e5 was trained with these prefixes: "Each input text should start with "query: " or
# "passage: "" (https://huggingface.co/intfloat/multilingual-e5-small). Without them it
# ranks worse and nothing fails, so callers use embed_passages() and embed_query().
QUERY_PREFIX = "query: "
PASSAGE_PREFIX = "passage: "


class Embedder(Protocol):
    """Anything with this encode() method: the real SentenceTransformer or a test fake.

    A Protocol, not a base class: an object matches by having the method (structural
    typing), so neither the model nor the fake has to inherit from anything. It asks only
    for what embed_texts() uses. Why: https://peps.python.org/pep-0544/.
    """

    def encode(self, texts: list[str], /, *, batch_size: int, normalize_embeddings: bool) -> np.ndarray:
        ...


def load_embedding_model() -> SentenceTransformer:
    """Load EMBEDDING_MODEL on the CPU (spec 005 AC-3.6). Called once, by lifespan.

    The model is kept in get_embeddings_cache_dir(), so it is downloaded only once
    (Docker volume locally, actions/cache in CI). Returns the concrete
    SentenceTransformer: this is the one place that creates it, and it matches Embedder,
    so callers that only need encode() can still ask for an Embedder.
    """
    return SentenceTransformer(EMBEDDING_MODEL, device="cpu",
                               cache_folder=get_embeddings_cache_dir())


def embed_texts(embedder: Embedder, texts: list[str]) -> np.ndarray:
    """Return one 384-number vector per text, shape (len(texts), 384). The texts go to the
    model as they are: use embed_passages() and embed_query(), which add e5's prefixes.

    normalize_embeddings=True gives unit-length vectors: then cosine similarity equals
    the dot product, so the search (spec 006) can use either pgvector operator and
    ranks the same way (plan section 5.2). batch_size=32 is sentence-transformers'
    default, written here so a change in the library does not change memory use.
    """
    return embedder.encode(texts, batch_size=32, normalize_embeddings=True)


def embed_passages(embedder: Embedder, texts: list[str]) -> np.ndarray:
    """Return the vectors of texts to be stored and searched (chunks), shape (len(texts), 384)."""
    return embed_texts(embedder, [PASSAGE_PREFIX + text for text in texts])


def embed_query(embedder: Embedder, question: str) -> np.ndarray:
    """Return the question's vector, shape (384,), ready for search_chunks() (spec 006
    AC-2.1).

    It goes through embed_texts(), so a question gets the same model and normalization as
    the stored chunks; only the prefix is different.
    """
    return embed_texts(embedder, [QUERY_PREFIX + question])[0]
