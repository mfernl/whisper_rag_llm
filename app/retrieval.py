"""Vector search for /ask (spec 006 R2): the chunks nearest to a question, restricted to
the sources the asker may read."""
from dataclasses import dataclass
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
    similarity is the cosine similarity to the question, from -1 to 1."""
    chunk_id: int
    text: str
    source_type: Literal["batch", "session"]
    source_id: str
    start_ms: int
    end_ms: int
    similarity: float
    owner: str


def search_chunks(db: Session, query_vector, *, username: str | None, k: int = 5) -> list[RetrievedChunk]:
    """Return the k chunks nearest to query_vector, the most similar first.

    username restricts the search to that user's sources; None searches every user's, so
    only pass None for an admin (AC-2.4). The filter is in the WHERE of the same statement
    as the ranking, so the database applies it before LIMIT and another user's chunk can
    never take one of the k places (AC-2.3).
    """
    # <=> in SQL. Smaller is nearer; 1 - distance is the similarity.
    distance = TranscriptionEmbeddings.embedding.cosine_distance(query_vector)
    # A chunk has a batch or a session, never both (check_one_source), so only one of the
    # two joins finds a row and COALESCE picks its username.
    owner = func.coalesce(BatchTranscription.username, RealTimeSession.username)

    query = (db.query(TranscriptionEmbeddings.id, TranscriptionEmbeddings.text,
                      TranscriptionEmbeddings.batch_id, TranscriptionEmbeddings.session_id,
                      TranscriptionEmbeddings.start_time, TranscriptionEmbeddings.end_time,
                      owner.label("owner"), (1 - distance).label("similarity"))
             .outerjoin(BatchTranscription,
                        TranscriptionEmbeddings.batch_id == BatchTranscription.batch_id)
             .outerjoin(RealTimeSession,
                        TranscriptionEmbeddings.session_id == RealTimeSession.session_id))
    if username is not None:
        query = query.filter(owner == username)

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
        )
        for row in query.order_by(distance).limit(k)
    ]
