"""Ingestion of transcriptions: chunks, embeddings and their rows (spec 005, plan
sections 5.1 and 5.3).

Functional core, imperative shell: the adapters (batch_to_segments, session_to_segments)
and build_chunks() are pure functions, no database and no model, so their rules are tested
without Docker; ingest() is the shell that embeds the chunks and writes them to the
database, for any IngestionSource (BatchSource, SessionSource).
"""
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Session

from app.embeddings import Embedder, embed_passages
from app.models import (BatchTranscription, RealTimeSession, RealTimeTranscription,
                        TranscriptionEmbeddings)

# One logger per module: each record carries the name "app.ingestion".
logger = logging.getLogger(__name__)

# 45 s, from the retrieval evaluation (spec 006 T3, ADR 0009); it was 30 s until then.
CHUNK_TARGET_MS = 45_000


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


def session_to_segments(created_at: datetime,
                        requests: list[tuple[datetime, list[dict]]]) -> list[TimedSegment]:
    """Turn a session's stored requests into one list of TimedSegments (spec 005 AC-3.3).

    `requests` is (received_at, stored segments) per request, in received order. Each
    request's segments start at 0, so they are shifted by the request's offset,
    received_at - created_at, rounded to whole ms. The result is one timeline from the
    session's creation, which build_chunks() then cuts like a batch (AC-3.2).
    """
    tsegments = []
    for received_at, segments in requests:
        offset_ms = round((received_at - created_at).total_seconds() * 1000)
        for segment in batch_to_segments(segments):
            tsegments.append(TimedSegment(segment.start_ms + offset_ms,
                                          segment.end_ms + offset_ms, segment.text))
    return tsegments


def build_chunks(segments: list[TimedSegment], target_ms: int = CHUNK_TARGET_MS) -> list[Chunk]:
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

class IngestionRow(Protocol):
    """What ingest() needs from a source's row: its ingestion status columns (AC-3.5).
    BatchTranscription and RealTimeSession both have them."""
    ingestion_status: str
    ingestion_attempts: int


class IngestionSource(Protocol):
    """One thing to ingest: a batch, or a closed real-time session (spec 005 R3).

    The parts that differ between sources live here; everything they share (chunking,
    embedding, the transaction, the status) lives in ingest(). Strategy pattern: ingest()
    takes any object with these three methods.
    """

    def key(self) -> dict[str, str]:
        """The trcpt_embedding column that links a chunk to this source, with its value:
        {"batch_id": ...} or {"session_id": ...}."""
        ...

    def load(self, db: Session) -> IngestionRow:
        """The source's row (it holds the ingestion status)."""
        ...

    def segments(self, db: Session, row: IngestionRow) -> list[TimedSegment]:
        """The source's segments, in ms from the start of the source (AC-3.3)."""
        ...


@dataclass(frozen=True)
class BatchSource:
    """A batch transcription (AC-3.1): its stored segments are already one timeline."""
    batch_id: str

    def key(self) -> dict[str, str]:
        return {"batch_id": self.batch_id}

    def load(self, db: Session) -> BatchTranscription:
        return db.query(BatchTranscription).filter_by(batch_id=self.batch_id).one()

    def segments(self, db: Session, row: BatchTranscription) -> list[TimedSegment]:
        return batch_to_segments(row.segments)


@dataclass(frozen=True)
class SessionSource:
    """A closed real-time session (AC-3.2): its requests, in received order (the id
    breaks ties, as in sessions.full_transcription()), become one timeline."""
    session_id: str

    def key(self) -> dict[str, str]:
        return {"session_id": self.session_id}

    def load(self, db: Session) -> RealTimeSession:
        return db.query(RealTimeSession).filter_by(session_id=self.session_id).one()

    def segments(self, db: Session, row: RealTimeSession) -> list[TimedSegment]:
        requests = (db.query(RealTimeTranscription)
                    .filter_by(session_id=self.session_id)
                    .order_by(RealTimeTranscription.received_at, RealTimeTranscription.id)
                    .all())
        return session_to_segments(row.created_at,
                                   [(r.received_at, r.segments) for r in requests])


def ingest(db: Session, embedder: Embedder, source: IngestionSource) -> None:
    """Chunk, embed and store one source: a batch or a session (spec 005 AC-3.1, AC-3.2,
    AC-3.5).

    Takes a source that names the row by id, not the row itself: the row is loaded here
    with this session, so the caller can run this in another thread with its own session
    (plan section 5.3).

    - Success, in one transaction: delete the source's old trcpt_embedding rows, insert
      one row per chunk (text, start and end in ms, vector, the source's id), set
      ingestion_status "done" and add 1 to ingestion_attempts, commit. Deleting first
      makes it idempotent: ingesting again never leaves duplicate chunks.
    - Any error (e.g. the embedder fails): log it, roll back (the old chunks stay), set
      "failed", add 1 to ingestion_attempts, commit. The error is not raised again, so
      the endpoint still answers with the transcription (Q10).
    - A source with no valid segment stores no rows, does not call the embedder, and
      ends as "done".
    If the database itself fails, the recovery in the except branch raises too: that is
    not an embedding failure, and the source keeps its last committed status.
    """
    try:
        row = source.load(db)
        chunks = build_chunks(source.segments(db, row))
        # The slow part (the model) runs before any change to the database. No chunks
        # (only invalid segments): no model call; the delete below still clears old chunks.
        embeddings = embed_passages(embedder, [c.text for c in chunks]) if chunks else []
        # Idempotent: a re-ingestion replaces the old chunks instead of adding to them.
        db.query(TranscriptionEmbeddings).filter_by(**source.key()).delete()
        for chunk, vector in zip(chunks, embeddings, strict=True):
            db.add(TranscriptionEmbeddings(**source.key(), embedding=vector,
                                           start_time=chunk.start_ms, end_time=chunk.end_ms,
                                           text=chunk.text))
        row.ingestion_status = "done"
        row.ingestion_attempts += 1
        db.commit()
    except Exception:
        # Logged first, so the original error is recorded even if the lines below fail.
        # logger.exception() adds the traceback; it is meant to be called in an except.
        logger.exception("Ingestion of %s failed", source)
        # The rollback undoes the delete and the inserts, and expires the row, so loading
        # it again reads ingestion_attempts as last committed.
        db.rollback()
        row = source.load(db)
        row.ingestion_status = "failed"
        row.ingestion_attempts += 1
        db.commit()
