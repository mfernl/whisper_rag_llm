"""Split transcriptions into chunks for embedding (spec 005, plan section 5.1).

Pure functions, no database and no model ("functional core"): an adapter turns each
source into TimedSegments, and build_chunks() applies the chunking rules to any source.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class TimedSegment:
    """One transcription segment; times in ms from the start of the source (AC-3.3)."""
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class Chunk:
    """A run of whole segments to embed; times in ms from the start of the source."""
    start_ms: int
    end_ms: int
    text: str


def batch_to_segments(segments: list[dict]) -> list[TimedSegment]:
    """Turn a batch's stored segments into TimedSegments (spec 005 AC-3.3).

    `segments` is the stored form written by to_stored_segments(): start and end are
    floats in seconds. They are rounded to whole ms, not truncated (2.01 * 1000 is
    2009.999... in floating point). Invalid texts are kept: build_chunks() drops them.
    """
    tsegments = []
    for segment in segments:
        ts = TimedSegment(
            start_ms=round(segment["start"] * 1000),
            end_ms=round(segment["end"] * 1000),
            text=segment["text"],
        )
        tsegments.append(ts)
    return tsegments


def build_chunks(segments: list[TimedSegment], target_ms: int = 30_000) -> list[Chunk]:
    """Split segments into chunks of about `target_ms` (spec 005 AC-3.1, AC-3.4).

    - Segments whose text is "..." or empty (after strip) are dropped first.
    - A chunk ends at the first new segment whose end is `target_ms` or more after the
      chunk's start; the time span counts, gaps included.
    - The next chunk starts with that last segment (one segment of overlap), unless the
      chunk had only one segment, so a long segment is never repeated.
    - The last chunk may be shorter; a chunk made of only the overlap is not created.
    - No valid segments gives [].
    Chunk text is the segment texts joined with one space.
    """
    valid = [s for s in segments if s.text.strip() not in ("...", "")]
    chunks = []
    current = []  # segments of the chunk being built
    new = 0  # how many segments in `current` are new (not the overlap)

    for segment in valid:
        current.append(segment)
        new += 1
        if current[-1].end_ms - current[0].start_ms >= target_ms:
            chunks.append(Chunk(
                start_ms=current[0].start_ms,
                end_ms=current[-1].end_ms,
                text=" ".join(c.text for c in current),
            ))
            if len(current) > 1:
                current = [segment]  # overlap: the last segment starts the next chunk
            else:
                current = []  # one segment: no overlap
            new = 0

    if new != 0:
        chunks.append(Chunk(
            start_ms=current[0].start_ms,
            end_ms=current[-1].end_ms,
            text=" ".join(c.text for c in current),
        ))
    return chunks
