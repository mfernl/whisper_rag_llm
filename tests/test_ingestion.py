"""Unit tests of the chunker and the batch adapter (spec 005 T4, plan section 5.1).

Pure code: no database, no model, no Docker. Times in TimedSegment and Chunk are
integer milliseconds from the start of the source (AC-3.3).
"""
from app.ingestion import Chunk, TimedSegment, batch_to_segments, build_chunks

# Don Quixote, chapter 1, as eight-second segments. Times in ms.
S1 = TimedSegment(4_000, 12_000, "En un lugar de la mancha, de cuyo nombre no quiero acordarme")
S2 = TimedSegment(13_000, 21_000, "no ha mucho tiempo que vivía, un hidalgo de los de lanza en astillero")
S3 = TimedSegment(22_300, 30_500, "adarga antigua, rocín flaco y galgo corredor. Una olla de algo más")
S4 = TimedSegment(31_000, 39_000, "vaca que carnero, salpicón las más noches, duelos y quebrantos")
S5 = TimedSegment(40_000, 48_000, "los sábados, lentejas los viernes, y algún palomino de añadidura")
S6 = TimedSegment(49_000, 57_000, "los domingos, consumían las tres partes de su hacienda.")
S7 = TimedSegment(58_000, 66_000, "El resto della concluían sayo de velarte, calzas de velludo para las fiestas")
SEGMENTS = [S1, S2, S3, S4, S5, S6, S7]


def join(*segments: TimedSegment) -> str:
    """The chunk text: segment texts joined with one space (plan section 5.1)."""
    return " ".join(s.text for s in segments)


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

    def test_one_segment_gives_one_chunk_with_its_real_times(self):
        """Spec 005 AC-3.1: a source shorter than 30 s gives one chunk with the real
        start and end of its segment (no padding)."""
        assert build_chunks([S1]) == [Chunk(4_000, 12_000, S1.text)]

    def test_boundary_exactly_at_30s_ends_the_chunk(self):
        """Spec 005 AC-3.1: a chunk ends at the first segment boundary AT or after
        30 s from the chunk's start (>=, not >); the next chunk starts with that
        last segment (one segment of overlap)."""
        a = TimedSegment(0, 10_000, "a")
        b = TimedSegment(10_000, 20_000, "b")
        c = TimedSegment(20_000, 30_000, "c")
        d = TimedSegment(30_000, 40_000, "d")

        assert build_chunks([a, b, c, d]) == [
            Chunk(0, 30_000, "a b c"),
            Chunk(20_000, 40_000, "c d"),
        ]

    def test_boundary_after_30s_with_one_segment_overlap(self):
        """Spec 005 AC-3.1: the 30 s count from the chunk's start (4 s), so chunk 1
        ends with S4 (ends at 39 s >= 34 s). Chunk 2 starts with S4 (overlap) and
        ends with S7 (66 s >= 61 s). No third chunk made only of the overlap."""
        assert build_chunks(SEGMENTS) == [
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

        assert build_chunks([a, b, c, TimedSegment(30_000, 31_000, "...")]) == [
            Chunk(0, 30_000, "a b c"),
        ]

    def test_last_chunk_shorter_than_30s(self):
        """Spec 005 AC-3.1: when the segments run out before 30 s, the last chunk
        ends with the last segment (here 31 s to 57 s, 26 s)."""
        assert build_chunks(SEGMENTS[:6]) == [
            Chunk(4_000, 39_000, join(S1, S2, S3, S4)),
            Chunk(31_000, 57_000, join(S4, S5, S6)),
        ]


class TestBuildChunksLongSegments:

    def test_single_segment_longer_than_30s_gives_one_chunk(self):
        """Spec 005 AC-3.1 (plan section 5.1): one segment over 30 s is one chunk with
        only it; the next chunk must not repeat it forever."""
        long = TimedSegment(4_000, 35_000, "largo")

        assert build_chunks([long]) == [Chunk(4_000, 35_000, "largo")]

    def test_no_overlap_after_a_chunk_of_one_segment(self):
        """Spec 005 AC-3.1 (plan section 5.1): the overlap is skipped when the chunk
        has one segment, so a long first segment is not copied into the next chunk."""
        long = TimedSegment(0, 35_000, "largo")
        short = TimedSegment(35_000, 40_000, "corto")

        assert build_chunks([long, short]) == [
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

        assert build_chunks([a, long, c]) == [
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
