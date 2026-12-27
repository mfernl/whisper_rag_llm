"""Vector search for /ask (spec 006 R2) and the agent (spec 007 R2): the chunks nearest to
a text, restricted to the sources the asker may read."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import BatchTranscription, RealTimeSession, TranscriptionEmbeddings

# The lowest similarity of a right chunk in the retrieval evaluation, 0.795, rounded down
# (spec 006 AC-1.8, T3). It belongs to the embedding model: e5's similarities are all high
# and close together, so it only stops questions far from every recording. The LLM has to
# answer "I don't know" to the rest.
RELEVANCE_THRESHOLD = 0.79


@dataclass(frozen=True)
class RetrievedChunk:
    """One search result (AC-2.2). Times are milliseconds from the start of the source;
    similarity is the cosine similarity to the question, from -1 to 1. source_date is when
    the batch was uploaded or the session started (spec 007 AC-3.5); it says nothing new
    about which chunk this is, so it doesn't count when two results are compared."""
    chunk_id: int
    text: str
    source_type: Literal["batch", "session"]
    source_id: str
    start_ms: int
    end_ms: int
    similarity: float
    owner: str
    source_date: datetime | None = field(default=None, compare=False)


def search_chunks(db: Session, query_vector, *, username: str | None, k: int = 5,
                  start: datetime | None = None, before: datetime | None = None,
                  source: tuple[Literal["batch", "session"], str] | None = None,
                  ) -> list[RetrievedChunk]:
    """Return the k chunks nearest to query_vector, the most similar first.

    username restricts the search to that user's sources; None searches every user's, so
    only pass None for an admin (AC-2.4). start, before (start <= date < before) and source
    (its type and id) are the agent's optional filters (spec 007 AC-2.2). Every filter is in
    the WHERE of the same statement as the ranking, so the database applies it before LIMIT
    and a chunk outside them can never take one of the k places (AC-2.3).
    """
    # <=> in SQL. Smaller is nearer; 1 - distance is the similarity.
    distance = TranscriptionEmbeddings.embedding.cosine_distance(query_vector)
    # A chunk has a batch or a session, never both (check_one_source), so only one of the
    # two joins finds a row and COALESCE picks its username and its date.
    owner = func.coalesce(BatchTranscription.username, RealTimeSession.username)
    source_date = func.coalesce(BatchTranscription.received_at, RealTimeSession.created_at)

    query = (db.query(TranscriptionEmbeddings.id, TranscriptionEmbeddings.text,
                      TranscriptionEmbeddings.batch_id, TranscriptionEmbeddings.session_id,
                      TranscriptionEmbeddings.start_time, TranscriptionEmbeddings.end_time,
                      owner.label("owner"), source_date.label("source_date"),
                      (1 - distance).label("similarity"))
             .outerjoin(BatchTranscription,
                        TranscriptionEmbeddings.batch_id == BatchTranscription.batch_id)
             .outerjoin(RealTimeSession,
                        TranscriptionEmbeddings.session_id == RealTimeSession.session_id))
    if username is not None:
        query = query.filter(owner == username)
    if start is not None:
        query = query.filter(source_date >= start)
    if before is not None:
        query = query.filter(source_date < before)
    if source is not None:
        source_type, source_id = source
        id_column = (TranscriptionEmbeddings.batch_id if source_type == "batch"
                     else TranscriptionEmbeddings.session_id)
        query = query.filter(id_column == source_id)

    return [
        RetrievedChunk(
            chunk_id=row.id,
            text=row.text,
            source_type="batch" if row.batch_id is not None else "session",
            source_id=row.batch_id if row.batch_id is not None else row.session_id,
            start_ms=row.start_time,
            end_ms=row.end_time,
            similarity=row.similarity,
            owner=row.owner,
            source_date=row.source_date,
        )
        for row in query.order_by(distance).limit(k)
    ]
