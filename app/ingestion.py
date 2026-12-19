"""Ingestion of transcriptions: chunks, embeddings and their rows (spec 005, plan
sections 5.1 and 5.3).

Functional core, imperative shell: the adapters (batch_to_segments) and build_chunks()
are pure functions, no database and no model, so their rules are tested without Docker;
ingest_batch() is the shell that embeds the chunks and writes them to the database.
"""
import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.embeddings import Embedder, embed_texts
from app.models import BatchTranscription, TranscriptionEmbeddings

# One logger per module: each record carries the name "app.ingestion".
logger = logging.getLogger(__name__)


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

def ingest_batch(db: Session, embedder: Embedder, b_id: str) -> None:
    """Chunk, embed and store one batch transcription (spec 005 AC-3.1, AC-3.5).

    Takes the batch_id, not the row: the row is loaded here with this session, so the
    caller can run this in another thread with its own session (plan section 5.3).

    - Success, in one transaction: delete the batch's old trcpt_embedding rows, insert
      one row per chunk (text, start and end in ms, vector), set ingestion_status
      "done" and add 1 to ingestion_attempts, commit. Deleting first makes it
      idempotent: ingesting again never leaves duplicate chunks.
    - Any error (e.g. the embedder fails): log it, roll back (the old chunks stay), set
      "failed", add 1 to ingestion_attempts, commit. The error is not raised again, so
      the endpoint still answers with the transcription (Q10).
    - A batch with no valid segment stores no rows, does not call the embedder, and ends
      as "done".
    If the database itself fails, the recovery in the except branch raises too: that is
    not an embedding failure, and the batch keeps its last committed status.
    """
    try:
        b_transcription = db.query(BatchTranscription).filter_by(batch_id=b_id).one()
        chunks = build_chunks(batch_to_segments(b_transcription.segments))
        # The slow part (the model) runs before any change to the database. No chunks
        # (only invalid segments): no model call; the delete below still clears old chunks.
        embeddings = embed_texts(embedder, [t.text for t in chunks]) if chunks else []
        # Idempotent: a re-ingestion replaces the old chunks instead of adding to them.
        db.query(TranscriptionEmbeddings).filter_by(batch_id=b_id).delete()
        for c,v in zip(chunks, embeddings, strict=True):
            t_emb = TranscriptionEmbeddings(
                batch_id = b_id,
                embedding = v,
                start_time = c.start_ms,
                end_time = c.end_ms,
                text = c.text
            )
            db.add(t_emb)
        b_transcription.ingestion_status = "done"
        b_transcription.ingestion_attempts += 1
        db.commit()
    except Exception:
        # Logged first, so the original error is recorded even if the lines below fail.
        # logger.exception() adds the traceback; it is meant to be called in an except.
        logger.exception("Ingestion of batch %s failed", b_id)
        # The rollback undoes the delete and the inserts, and expires the row, so the
        # query below reads ingestion_attempts again as last committed.
        db.rollback()
        b_transcription = db.query(BatchTranscription).filter_by(batch_id=b_id).one()
        b_transcription.ingestion_status = "failed"
        b_transcription.ingestion_attempts += 1
        db.add(b_transcription)
        db.commit()
