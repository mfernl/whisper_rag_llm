"""Text embeddings for ingestion (spec 005): load MiniLM once and turn texts into vectors.

The model is loaded once at startup by lifespan and kept in app.state.embedder
(AC-3.6). The rest of the app depends on the Embedder protocol, not on
sentence-transformers, so tests can pass a fake (conftest.py, fake_embedder).
"""
from typing import Protocol

import numpy as np
from sentence_transformers import SentenceTransformer

from app.config import get_embeddings_cache_dir


class Embedder(Protocol):
    """Anything with this encode() method: the real SentenceTransformer or a test fake.

    A Protocol, not a base class: an object matches by having the method (structural
    typing), so neither MiniLM nor the fake has to inherit from anything. It asks only
    for what embed_texts() uses. Why: docs/theory/python-typing.md.
    """

    def encode(self, texts: list[str], /, *, batch_size: int, normalize_embeddings: bool) -> np.ndarray:
        ...


def load_embedding_model() -> SentenceTransformer:
    """Load all-MiniLM-L6-v2 on the CPU (spec 005 AC-3.6). Called once, by lifespan.

    The model is kept in get_embeddings_cache_dir(), so it is downloaded only once
    (Docker volume locally, actions/cache in CI). Returns the concrete
    SentenceTransformer: this is the one place that creates it, and it matches Embedder,
    so callers that only need encode() can still ask for an Embedder.
    """
    return SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2", device="cpu",
                               cache_folder=get_embeddings_cache_dir())


def embed_texts(embedder: Embedder, texts: list[str]) -> np.ndarray:
    """Return one 384-number vector per text, shape (len(texts), 384).

    normalize_embeddings=True gives unit-length vectors: then cosine similarity equals
    the dot product, so the search (spec 006) can use either pgvector operator and
    ranks the same way (plan section 5.2). batch_size=32 is sentence-transformers'
    default, written here so a change in the library does not change memory use.
    """
    return embedder.encode(texts, batch_size=32, normalize_embeddings=True)
