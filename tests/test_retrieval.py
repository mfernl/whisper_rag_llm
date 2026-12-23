"""Spec 006 R2: search_chunks() finds the nearest chunks the asker may read.

The chunks are inserted directly with hand-picked unit vectors and the query vector is
passed straight in, so the expected order is known without any embedding model (plan
section 8).
"""
from datetime import datetime, timezone

import numpy as np
import pytest

from app.models import BatchTranscription, RealTimeSession, TranscriptionEmbeddings
from app.retrieval import RetrievedChunk, search_chunks


def vector(similarity):
    """Supports spec 006 AC-2.2: a unit vector whose cosine similarity to QUERY is
    `similarity`. QUERY lies on the first axis, so the first number is the similarity and
    the second one completes the length to 1."""
    v = np.zeros(384)
    v[0] = similarity
    v[1] = np.sqrt(1 - similarity ** 2)
    return v


QUERY = vector(1.0)


def add_batch(db_session, username, batch_id):
    """Supports spec 006 R2: one stored /upload, for chunks to point to."""
    db_session.add(BatchTranscription(batch_id=batch_id, username=username,
                                      received_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
                                      audio_duration_ms=300_000, segments=[]))
    db_session.flush()   # the source row first: the chunk's foreign key points to it


def add_chunk(db_session, similarity, text="a chunk", start_ms=0, end_ms=30_000, **source):
    """Supports spec 006 R2: one chunk of batch_id=... or session_id=..., at a known
    similarity to QUERY. Returns its id."""
    chunk = TranscriptionEmbeddings(embedding=vector(similarity), text=text,
                                    start_time=start_ms, end_time=end_ms, **source)
    db_session.add(chunk)
    db_session.flush()
    return chunk.id


@pytest.fixture
def batches(db_session, user, other_user):
    """Supports spec 006 R2: articuno and zapdos have one empty batch each."""
    add_batch(db_session, user.username, "articuno#B1")
    add_batch(db_session, other_user.username, "zapdos#B1")


class TestRanking:

    def test_five_nearest_in_order(self, db_session, user, batches):
        """Spec 006 AC-2.2: of 7 chunks, the 5 most similar come back, the best first. They
        are inserted in another order, so insertion order can't pass for ranking."""
        for similarity in (0.3, 0.9, 0.1, 0.7, 0.5, 0.8, 0.2):
            add_chunk(db_session, similarity, batch_id="articuno#B1")

        found = search_chunks(db_session, QUERY, username=user.username)

        assert [c.similarity for c in found] == pytest.approx([0.9, 0.8, 0.7, 0.5, 0.3])

    def test_k_limits_the_results(self, db_session, user, batches):
        """Spec 006 AC-2.2: k sets how many chunks come back."""
        for similarity in (0.3, 0.9, 0.7):
            add_chunk(db_session, similarity, batch_id="articuno#B1")

        found = search_chunks(db_session, QUERY, username=user.username, k=2)

        assert [c.similarity for c in found] == pytest.approx([0.9, 0.7])

    def test_fields_of_a_batch_and_a_session_chunk(self, db_session, user, batches, rt):
        """Spec 006 AC-2.2: a result has the chunk's id, text, times and similarity, and the
        type, id and owner of its source, for a batch and for a real-time session."""
        batch_chunk = add_chunk(db_session, 1.0, "from the upload", 1_000, 31_000,
                                batch_id="articuno#B1")
        session_chunk = add_chunk(db_session, 0.5, "from the session", 2_000, 32_000,
                                  session_id=rt.session_id)

        found = search_chunks(db_session, QUERY, username=user.username)

        assert found == [
            RetrievedChunk(chunk_id=batch_chunk, text="from the upload", source_type="batch",
                           source_id="articuno#B1", start_ms=1_000, end_ms=31_000,
                           similarity=pytest.approx(1.0), owner="articuno"),
            RetrievedChunk(chunk_id=session_chunk, text="from the session",
                           source_type="session", source_id=rt.session_id, start_ms=2_000,
                           end_ms=32_000, similarity=pytest.approx(0.5), owner="articuno"),
        ]


class TestOwnerFilter:

    def test_other_users_chunks_never_appear(self, db_session, user, other_user, batches):
        """Spec 006 AC-2.3: zapdos has 5 batch chunks and 1 session chunk identical to the
        query, articuno one weak chunk; articuno still gets their own. Enough to fill all 5
        places: a filter applied after LIMIT would leave articuno with nothing."""
        db_session.add(RealTimeSession(session_id="zapdos#S1", username=other_user.username))
        db_session.flush()
        for _ in range(5):
            add_chunk(db_session, 1.0, batch_id="zapdos#B1")
        add_chunk(db_session, 1.0, session_id="zapdos#S1")
        own = add_chunk(db_session, 0.1, batch_id="articuno#B1")

        found = search_chunks(db_session, QUERY, username=user.username)

        assert [c.chunk_id for c in found] == [own]

    def test_admin_searches_every_user(self, db_session, batches):
        """Spec 006 AC-2.4: username=None (an admin) returns chunks of two users, each with
        its owner."""
        add_chunk(db_session, 0.9, batch_id="zapdos#B1")
        add_chunk(db_session, 0.8, batch_id="articuno#B1")

        found = search_chunks(db_session, QUERY, username=None)

        assert [c.owner for c in found] == ["zapdos", "articuno"]

    def test_user_without_chunks_gets_an_empty_list(self, db_session, user, batches):
        """Spec 006 AC-2.5: a user with no chunks gets [], even if another user has some.
        (That /ask then skips the LLM is tested with the endpoint, T8.)"""
        add_chunk(db_session, 1.0, batch_id="zapdos#B1")

        assert search_chunks(db_session, QUERY, username=user.username) == []
