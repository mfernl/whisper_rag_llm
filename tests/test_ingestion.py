"""Tests of ingestion (spec 005, plan sections 5.1 and 5.3).

T4: the chunker and the batch adapter, pure code (no database, no model, no Docker).
T5: ingest() of a batch on the test database (Docker) with the fake embedder.
T8: the session adapter (pure) and ingest() of a session (Docker, fake embedder).
Times in TimedSegment and Chunk are integer milliseconds from the start of the
source (AC-3.3).
"""
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from app.embeddings import embed_passages
from app.ingestion import (BatchSource, Chunk, SessionSource, TimedSegment,
                           batch_to_segments, build_chunks, ingest, session_to_segments)
from app.models import BatchTranscription, RealTimeSession, RealTimeTranscription
from tests.helpers import chunk_rows

# Don Quijote, chapter 1, as eight-second segments. Times in ms.
S1 = TimedSegment(4_000, 12_000, "En un lugar de la mancha, de cuyo nombre no quiero acordarme")
S2 = TimedSegment(13_000, 21_000, "no ha mucho tiempo que vivía, un hidalgo de los de lanza en astillero")
S3 = TimedSegment(22_300, 30_500, "adarga antigua, rocín flaco y galgo corredor. Una olla de algo más")
S4 = TimedSegment(31_000, 39_000, "vaca que carnero, salpicón las más noches, duelos y quebrantos")
S5 = TimedSegment(40_000, 48_000, "los sábados, lentejas los viernes, y algún palomino de añadidura")
S6 = TimedSegment(49_000, 57_000, "los domingos, consumían las tres partes de su hacienda.")
S7 = TimedSegment(58_000, 66_000, "El resto della concluían sayo de velarte, calzas de velludo para las fiestas")
SEGMENTS = [S1, S2, S3, S4, S5, S6, S7]

# Stored form (floats in seconds, as to_stored_segments() writes them). Long enough
# for two chunks; the "..." segment must never reach a chunk (AC-3.4).
STORED_SEGMENTS = [
    {"start": 0.0, "end": 12.0, "text": "En un lugar de la mancha"},
    {"start": 12.0, "end": 13.0, "text": "..."},
    {"start": 13.0, "end": 25.0, "text": "de cuyo nombre no quiero acordarme"},
    {"start": 25.0, "end": 37.0, "text": "no ha mucho tiempo que vivía un hidalgo"},
    {"start": 37.0, "end": 45.0, "text": "de los de lanza en astillero"},
    {"start": 45.0, "end": 57.0, "text": "adarga antigua, rocín flaco y galgo corredor"},
]


def join(*segments: TimedSegment) -> str:
    """The chunk text: segment texts joined with one space (plan section 5.1)."""
    return " ".join(s.text for s in segments)


def chunks_of_30s(segments: list[TimedSegment]) -> list[Chunk]:
    """Supports spec 005 AC-3.1: the chunking rules are tested with 30 s, the size these
    examples were written for; the rules don't depend on it. The real size has its own test."""
    return build_chunks(segments, target_ms=30_000)


class TestBuildChunksInvalidSegments:

    def test_no_segments_gives_no_chunk(self):
        """Spec 005 AC-3.4: a source with no segments produces no chunk."""
        assert build_chunks([]) == []

    def test_only_invalid_segments_give_no_chunk(self):
        """Spec 005 AC-3.4: "..." (invalid) and empty texts are not embedded, so a
        source with only those produces no chunk. Whitespace-only counts as empty."""
        segments = [
            TimedSegment(0, 2_000, "..."),
            TimedSegment(2_000, 4_000, ""),
            TimedSegment(4_000, 6_000, "   "),
        ]

        assert build_chunks(segments) == []

    def test_invalid_segments_are_left_out_of_the_text(self):
        """Spec 005 AC-3.4: invalid segments between valid ones are dropped; the
        chunk holds only the valid texts and ends at the last valid segment."""
        a = TimedSegment(0, 5_000, "uno")
        b = TimedSegment(6_000, 10_000, "dos")
        segments = [a, TimedSegment(5_000, 6_000, "..."), b, TimedSegment(10_000, 12_000, "")]

        assert build_chunks(segments) == [Chunk(0, 10_000, "uno dos")]


class TestBuildChunksBoundaries:

    def test_default_size_is_45s(self):
        """Spec 005 AC-3.1 (45 s since spec 006 T3b, ADR 0009): without a size, the chunk
        ends at the first segment boundary at or after 45 s, not at 40 s."""
        segments = [TimedSegment(t, t + 5_000, str(t // 1000)) for t in range(0, 60_000, 5_000)]

        assert [(c.start_ms, c.end_ms) for c in build_chunks(segments)] == [
            (0, 45_000), (40_000, 60_000)]

    def test_one_segment_gives_one_chunk_with_its_real_times(self):
        """Spec 005 AC-3.1: a source shorter than 30 s gives one chunk with the real
        start and end of its segment (no padding)."""
        assert chunks_of_30s([S1]) == [Chunk(4_000, 12_000, S1.text)]

    def test_boundary_exactly_at_30s_ends_the_chunk(self):
        """Spec 005 AC-3.1: a chunk ends at the first segment boundary AT or after
        30 s from the chunk's start (>=, not >); the next chunk starts with that
        last segment (one segment of overlap)."""
        a = TimedSegment(0, 10_000, "a")
        b = TimedSegment(10_000, 20_000, "b")
        c = TimedSegment(20_000, 30_000, "c")
        d = TimedSegment(30_000, 40_000, "d")

        assert chunks_of_30s([a, b, c, d]) == [
            Chunk(0, 30_000, "a b c"),
            Chunk(20_000, 40_000, "c d"),
        ]

    def test_boundary_after_30s_with_one_segment_overlap(self):
        """Spec 005 AC-3.1: the 30 s count from the chunk's start (4 s), so chunk 1
        ends with S4 (ends at 39 s >= 34 s). Chunk 2 starts with S4 (overlap) and
        ends with S7 (66 s >= 61 s). No third chunk made only of the overlap."""
        assert chunks_of_30s(SEGMENTS) == [
            Chunk(4_000, 39_000, join(S1, S2, S3, S4)),
            Chunk(31_000, 66_000, join(S4, S5, S6, S7)),
        ]

    def test_no_chunk_of_only_the_overlap_when_the_source_ends_invalid(self):
        """Spec 005 AC-3.1, AC-3.4: when the segment that closes a chunk is the last
        valid one and only invalid segments follow, no second chunk is made from the
        overlap alone, and "..." never reaches a chunk's text."""
        a = TimedSegment(0, 10_000, "a")
        b = TimedSegment(10_000, 20_000, "b")
        c = TimedSegment(20_000, 30_000, "c")

        assert chunks_of_30s([a, b, c, TimedSegment(30_000, 31_000, "...")]) == [
            Chunk(0, 30_000, "a b c"),
        ]

    def test_last_chunk_shorter_than_30s(self):
        """Spec 005 AC-3.1: when the segments run out before 30 s, the last chunk
        ends with the last segment (here 31 s to 57 s, 26 s)."""
        assert chunks_of_30s(SEGMENTS[:6]) == [
            Chunk(4_000, 39_000, join(S1, S2, S3, S4)),
            Chunk(31_000, 57_000, join(S4, S5, S6)),
        ]


class TestBuildChunksLongSegments:

    def test_single_segment_longer_than_30s_gives_one_chunk(self):
        """Spec 005 AC-3.1 (plan section 5.1): one segment over 30 s is one chunk with
        only it; the next chunk must not repeat it forever."""
        long = TimedSegment(4_000, 35_000, "largo")

        assert chunks_of_30s([long]) == [Chunk(4_000, 35_000, "largo")]

    def test_no_overlap_after_a_chunk_of_one_segment(self):
        """Spec 005 AC-3.1 (plan section 5.1): the overlap is skipped when the chunk
        has one segment, so a long first segment is not copied into the next chunk."""
        long = TimedSegment(0, 35_000, "largo")
        short = TimedSegment(35_000, 40_000, "corto")

        assert chunks_of_30s([long, short]) == [
            Chunk(0, 35_000, "largo"),
            Chunk(35_000, 40_000, "corto"),
        ]

    def test_long_overlap_segment_does_not_close_the_chunk_alone(self):
        """Spec 005 AC-3.1: a chunk after the first holds the overlap plus 
        at least one new segment, so a long overlap segment that already 
        lasts 30 s does not make a chunk on its own."""
        a = TimedSegment(0, 10_000, "a")
        long = TimedSegment(10_000, 45_000, "largo")
        c = TimedSegment(45_000, 50_000, "c")

        assert chunks_of_30s([a, long, c]) == [
            Chunk(0, 45_000, "a largo"),
            Chunk(10_000, 50_000, "largo c"),
        ]


class TestBatchToSegments:

    def test_stored_segments_become_timed_segments_in_ms(self):
        """Spec 005 AC-3.3: a batch's stored segments (start/end are floats in
        seconds, as to_stored_segments() writes them, plan section 3.3) become
        TimedSegments in ms."""
        stored = [
            {"start": 4.0, "end": 12.0, "text": "uno"},
            {"start": 12.5, "end": 20.25, "text": "..."},
        ]

        assert batch_to_segments(stored) == [
            TimedSegment(4_000, 12_000, "uno"),
            TimedSegment(12_500, 20_250, "..."),
        ]

    def test_seconds_are_rounded_not_truncated(self):
        """Spec 005 AC-3.3: 2.01 * 1000 is 2009.999... in floating point, so int()
        would give 2009; the adapter rounds to 2010 and returns an int."""
        [segment] = batch_to_segments([{"start": 2.01, "end": 4.02, "text": "x"}])

        assert segment == TimedSegment(2_010, 4_020, "x")
        assert isinstance(segment.start_ms, int)
        assert isinstance(segment.end_ms, int)


@pytest.fixture
def stored_batch(db_session, user):
    """Supports spec 005 T5: a stored batch as /upload leaves it (status pending,
    0 attempts), with STORED_SEGMENTS."""
    batch = BatchTranscription(batch_id="articuno#T5", username=user.username,
                               received_at=datetime(2026, 12, 18, tzinfo=timezone.utc),
                               audio_duration_ms=57_000, segments=STORED_SEGMENTS)
    db_session.add(batch)
    db_session.commit()
    return batch


def ingest_stored(db_session, embedder, batch):
    """Supports spec 005 T5: the ONE place the batch tests call ingest(), so a change of
    its signature changes only this line (it did: ingest_batch() became ingest())."""
    ingest(db_session, embedder, BatchSource(batch.batch_id))


def expected_chunks():
    """Supports spec 005 T5: the chunks of STORED_SEGMENTS, from the T4 functions."""
    return build_chunks(batch_to_segments(STORED_SEGMENTS))


def as_tuples(rows):
    """Supports spec 005 T5: (text, start_time, end_time) of each row, to compare rows
    with chunks or with other rows."""
    return [(row.text, row.start_time, row.end_time) for row in rows]


class TestIngestBatch:

    def test_one_row_per_chunk_with_text_times_and_source(self, db_session, fake_embedder,
                                                         stored_batch):
        """Spec 005 AC-3.1, AC-3.3: ingest() stores one trcpt_embedding row per chunk
        of the batch, with the chunk's text, start and end in ms, the batch_id, and no
        session_id."""
        ingest_stored(db_session, fake_embedder, stored_batch)

        rows = chunk_rows(db_session, stored_batch.batch_id) # the embeddings TranscriptionEmbeddings
        chunks = expected_chunks()
        assert len(chunks) == 2   # guard: the data really gives two chunks
        assert as_tuples(rows) == [(c.text, c.start_ms, c.end_ms) for c in chunks]
        assert all(row.batch_id == stored_batch.batch_id for row in rows)
        assert all(row.session_id is None for row in rows)
        assert all("..." not in row.text for row in rows)

    def test_each_row_stores_the_embedding_of_its_text(self, db_session, fake_embedder,
                                                       stored_batch):
        """Spec 005 AC-3.1: each row's vector is the embedding of that row's text (not of
        another chunk's: a mix-up in the pairing would fail here)."""
        ingest_stored(db_session, fake_embedder, stored_batch)

        rows = chunk_rows(db_session, stored_batch.batch_id)
        assert len(rows) == 2
        for row in rows:
            # FakeEmbedder is deterministic: the same text gives the same vector again.
            expected = embed_passages(fake_embedder, [row.text])[0]
            assert np.allclose(row.embedding, expected, atol=1e-6)

    def test_success_sets_done_and_counts_the_attempt(self, db_session, fake_embedder,
                                                      stored_batch):
        """Spec 005 AC-3.5: after a successful ingestion the batch's status is "done" and
        ingestion_attempts is 1."""
        ingest_stored(db_session, fake_embedder, stored_batch)

        db_session.refresh(stored_batch)
        assert stored_batch.ingestion_status == "done"
        assert stored_batch.ingestion_attempts == 1

    def test_failure_sets_failed_and_keeps_the_transcription(self, db_session,
                                                             fake_embedder, stored_batch):
        """Spec 005 AC-3.5: if embedding fails, ingest() does not raise; no chunk is
        stored, the status is "failed", ingestion_attempts is 1, and the stored segments
        are unchanged."""
        fake_embedder.fail = True

        ingest_stored(db_session, fake_embedder, stored_batch)   # must not raise

        assert len(fake_embedder.calls) == 1   # it failed in the embedder, not before
        assert chunk_rows(db_session, stored_batch.batch_id) == []
        db_session.refresh(stored_batch)
        assert stored_batch.ingestion_status == "failed"
        assert stored_batch.ingestion_attempts == 1
        assert stored_batch.segments == STORED_SEGMENTS

    def test_ingesting_twice_leaves_no_duplicates(self, db_session, fake_embedder,
                                                  stored_batch):
        """Spec 005 AC-3.5 (plan section 5.3, idempotent): ingesting the same batch twice
        leaves the same chunks as once, and ingestion_attempts is 2."""
        ingest_stored(db_session, fake_embedder, stored_batch)
        once = as_tuples(chunk_rows(db_session, stored_batch.batch_id))

        ingest_stored(db_session, fake_embedder, stored_batch)

        assert as_tuples(chunk_rows(db_session, stored_batch.batch_id)) == once
        db_session.refresh(stored_batch)
        assert stored_batch.ingestion_status == "done"
        assert stored_batch.ingestion_attempts == 2

    def test_failed_retry_keeps_the_previous_chunks(self, db_session, fake_embedder,
                                                    stored_batch):
        """Spec 005 AC-3.5 (plan section 5.3, one transaction): if a second ingestion
        fails, the delete of the old chunks is rolled back with it, so the chunks of the
        first ingestion are still there; the status is "failed"."""
        ingest_stored(db_session, fake_embedder, stored_batch)
        first_ids = [row.id for row in chunk_rows(db_session, stored_batch.batch_id)]
        fake_embedder.fail = True

        ingest_stored(db_session, fake_embedder, stored_batch)

        assert [row.id for row in chunk_rows(db_session, stored_batch.batch_id)] == first_ids
        db_session.refresh(stored_batch)
        assert stored_batch.ingestion_status == "failed"
        assert stored_batch.ingestion_attempts == 2

    def test_no_valid_segments_gives_no_rows_and_done(self, db_session, fake_embedder,
                                                      stored_batch):
        """Spec 005 AC-3.4, AC-3.5: a batch with only invalid segments stores no chunk; its
        ingestion still ends as "done" (there was nothing to embed, nothing failed), and
        the embedder is not called (decided in T5: no model call for nothing)."""
        stored_batch.segments = [{"start": 0.0, "end": 2.0, "text": "..."}]
        db_session.commit()

        ingest_stored(db_session, fake_embedder, stored_batch)

        assert fake_embedder.calls == []
        assert chunk_rows(db_session, stored_batch.batch_id) == []
        db_session.refresh(stored_batch)
        assert stored_batch.ingestion_status == "done"
        assert stored_batch.ingestion_attempts == 1


# --- T8: real-time sessions (AC-3.2, AC-3.3, AC-3.5) -----------------------------------

T0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)   # the session's created_at


class TestSessionToSegments:

    def test_each_request_is_shifted_by_its_offset(self):
        """Spec 005 AC-3.3: a session segment's times are its own times plus its request's
        offset, received_at - created_at, in ms; requests keep their received order."""
        requests = [
            (T0 + timedelta(seconds=1), [{"start": 0.0, "end": 1.5, "text": "uno"}]),
            (T0 + timedelta(seconds=4), [{"start": 0.0, "end": 1.0, "text": "dos"},
                                         {"start": 1.0, "end": 2.0, "text": "tres"}]),
        ]

        assert session_to_segments(T0, requests) == [
            TimedSegment(1_000, 2_500, "uno"),
            TimedSegment(4_000, 5_000, "dos"),
            TimedSegment(5_000, 6_000, "tres"),
        ]

    def test_offset_is_rounded_to_whole_ms(self):
        """Spec 005 AC-3.3: offsets are integer ms; received_at has microseconds, so the
        offset is rounded (1.0006 s -> 1001 ms), like the batch times."""
        requests = [(T0 + timedelta(microseconds=1_000_600),
                     [{"start": 0.0, "end": 1.0, "text": "uno"}])]

        assert session_to_segments(T0, requests) == [TimedSegment(1_001, 2_001, "uno")]

    def test_no_requests_gives_no_segments(self):
        """Spec 005 AC-3.4: a session closed without requests has nothing to chunk."""
        assert session_to_segments(T0, []) == []


# Four requests of a session, 16 s apart, each with one 15 s segment (the first also
# has a "..."). Offsets 0, 16, 32 and 48 s: the segments span 0-15, 16-31, 32-47 and
# 48-63 s, so there are two chunks, 0-47 s and 32-63 s (one segment of overlap), and each one holds
# segments of two requests (AC-3.2).
SESSION_REQUESTS = [
    (T0, [{"start": 0.0, "end": 15.0, "text": "En un lugar de la mancha"},
          {"start": 15.0, "end": 16.0, "text": "..."}]),
    (T0 + timedelta(seconds=16), [{"start": 0.0, "end": 15.0, "text": "de cuyo nombre"}]),
    (T0 + timedelta(seconds=32), [{"start": 0.0, "end": 15.0, "text": "no quiero acordarme"}]),
    (T0 + timedelta(seconds=48), [{"start": 0.0, "end": 15.0, "text": "no ha mucho tiempo"}]),
]


@pytest.fixture
def closed_session(db_session, user):
    """Supports spec 005 T8: a closed session with SESSION_REQUESTS stored, as
    /cerrarRTsession or the sweeper leave it (ingestion pending, 0 attempts). The
    requests are added in reverse order, so only ordering by received_at gives the
    right chunks."""
    session = RealTimeSession(session_id="articuno#T8", username=user.username,
                              created_at=T0, closed_at=T0 + timedelta(minutes=5))
    db_session.add(session)
    for received_at, segments in reversed(SESSION_REQUESTS):
        db_session.add(RealTimeTranscription(session_id=session.session_id,
                                             received_at=received_at,
                                             audio_duration_ms=15_000, segments=segments))
    db_session.commit()
    return session


class TestIngestSession:

    def test_chunks_span_requests_with_the_session_id(self, db_session, fake_embedder,
                                                      closed_session):
        """Spec 005 AC-3.2, AC-3.3: ingest() chunks all the session's requests in
        received order, as one source: a chunk can hold segments of two requests, times
        are ms from the session's creation, rows carry the session_id and no batch_id."""
        ingest(db_session, fake_embedder, SessionSource(closed_session.session_id))

        rows = chunk_rows(db_session, session_id=closed_session.session_id)
        expected = build_chunks(session_to_segments(T0, SESSION_REQUESTS))
        assert [(r.text, r.start_time, r.end_time) for r in rows] == [
            (c.text, c.start_ms, c.end_ms) for c in expected]
        assert [(r.text, r.start_time, r.end_time) for r in rows] == [
            ("En un lugar de la mancha de cuyo nombre no quiero acordarme", 0, 47_000),
            ("no quiero acordarme no ha mucho tiempo", 32_000, 63_000),
        ]   # written out too: a wrong adapter would also change `expected` above
        assert all(r.session_id == closed_session.session_id for r in rows)
        assert all(r.batch_id is None for r in rows)

    def test_success_sets_done_and_counts_the_attempt(self, db_session, fake_embedder,
                                                      closed_session):
        """Spec 005 AC-3.5: after a successful ingestion the session's status is "done"
        and ingestion_attempts is 1; ingesting again replaces the chunks (no duplicates)."""
        ingest(db_session, fake_embedder, SessionSource(closed_session.session_id))
        once = [r.text for r in chunk_rows(db_session, session_id=closed_session.session_id)]
        ingest(db_session, fake_embedder, SessionSource(closed_session.session_id))

        again = [r.text for r in chunk_rows(db_session, session_id=closed_session.session_id)]
        assert again == once
        db_session.refresh(closed_session)
        assert closed_session.ingestion_status == "done"
        assert closed_session.ingestion_attempts == 2

    def test_failure_sets_failed_and_keeps_the_requests(self, db_session, fake_embedder,
                                                        closed_session):
        """Spec 005 AC-3.5: if embedding fails, ingest() does not raise; no chunk
        is stored, the status is "failed" after 1 attempt, and the stored requests stay."""
        fake_embedder.fail = True

        # must not raise
        ingest(db_session, fake_embedder, SessionSource(closed_session.session_id))

        assert chunk_rows(db_session, session_id=closed_session.session_id) == []
        db_session.refresh(closed_session)
        assert closed_session.ingestion_status == "failed"
        assert closed_session.ingestion_attempts == 1
        assert db_session.query(RealTimeTranscription).filter_by(
            session_id=closed_session.session_id).count() == len(SESSION_REQUESTS)

    def test_session_without_requests_is_done_without_the_model(self, db_session,
                                                                 fake_embedder, rt):
        """Spec 005 AC-3.4, AC-3.5: a session with no requests stores no chunk, does not
        call the embedder, and ends as "done" (nothing failed)."""
        ingest(db_session, fake_embedder, SessionSource(rt.session_id))

        assert fake_embedder.calls == []
        db_session.refresh(rt)
        assert rt.ingestion_status == "done"
        assert rt.ingestion_attempts == 1
