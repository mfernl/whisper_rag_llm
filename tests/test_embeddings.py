"""Tests with the real multilingual-e5-small model (spec 005 T2; ADR 0009).

Every other test uses FakeEmbedder (conftest.py); these are the only ones that load
the model, so a broken pin or a model change shows up here. The model is downloaded once
into EMBEDDINGS_CACHE_DIR (CI restores it from actions/cache, plan P1).
"""
import numpy as np
import pytest

from app.embeddings import (embed_passages, embed_query, embed_texts,
                            load_embedding_model)


@pytest.fixture(scope="module")
def real_embedder():
    """Supports spec 005 AC-3.6: the real model, loaded once for this file
    (loading takes seconds)."""
    return load_embedding_model()


class TestRealEmbedder:

    def test_two_texts_give_two_384_vectors(self, real_embedder):
        """Spec 005 AC-3.1: embed_texts() gives one vector per text,
        384 float32 numbers each, the size the trcpt_embedding column stores."""
        vectors = embed_texts(real_embedder, ["the cat sleeps", "stock prices fell"])

        assert isinstance(vectors, np.ndarray)
        assert vectors.shape == (2, 384)
        assert vectors.dtype == np.float32

    def test_vectors_have_unit_length(self, real_embedder):
        """Spec 005 AC-3.1 (plan section 5.2): the vectors are normalized to length 1,
        so cosine similarity equals the dot product in the search (spec 006)."""
        vectors = embed_texts(real_embedder, ["the cat sleeps", "stock prices fell"])

        assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-5)

    def test_an_english_question_finds_the_spanish_chunk(self, real_embedder):
        """Spec 006 AC-1.7 (ADR 0009): the model is multilingual: a question in English is
        nearer to the Spanish chunk with its answer than to another Spanish chunk."""
        chunks = embed_passages(real_embedder, ["La reunión se movió al martes por la tarde.",
                                                "El motor tiene dos litros y un turbo."])

        answer, other = chunks @ embed_query(real_embedder, "When is the meeting?")

        assert answer > other


class TestEmbedTexts:

    def test_asks_for_normalized_vectors(self, fake_embedder):
        """Spec 005 AC-3.1 (plan section 5.2): embed_texts() passes the texts as they are
        and asks for normalize_embeddings=True. Checked on the call, not on the result:
        the model has its own Normalize layer, so its vectors have length 1 even
        without the flag, and the real-model test above could not notice it missing."""
        embed_texts(fake_embedder, ["a", "b"])

        assert fake_embedder.calls == [
            (["a", "b"], {"batch_size": 32, "normalize_embeddings": True})
        ]


class TestEmbedPassages:

    def test_chunks_get_the_passage_prefix(self, fake_embedder):
        """Spec 006 AC-2.1 (ADR 0009): e5 expects "passage: " before a stored text; without
        it the search gets worse and nothing else would fail."""
        embed_passages(fake_embedder, ["a", "b"])

        assert fake_embedder.calls == [
            (["passage: a", "passage: b"], {"batch_size": 32, "normalize_embeddings": True})
        ]


class TestEmbedQuery:

    def test_question_is_embedded_like_the_chunks(self, fake_embedder):
        """Spec 006 AC-2.1: the question goes through the embedder with the same options as
        the chunks at ingestion and e5's question prefix, and comes back as one vector of 384 numbers (not a list of
        one), the shape search_chunks() needs."""
        question_vector = embed_query(fake_embedder, "what was decided?")

        assert fake_embedder.calls == [
            (["query: what was decided?"], {"batch_size": 32, "normalize_embeddings": True})
        ]
        assert question_vector.shape == (384,)
