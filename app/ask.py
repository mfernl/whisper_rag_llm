"""The steps of POST /ask in order (spec 006 R2 to R6; plan section 5).

app/main.py handles HTTP and calls ask_question(); each step's own rules live in retrieval.py,
answers.py and llm.py. Like app/limits.py, it raises HTTPException for the cases a client must
tell apart.
"""
import logging
import time
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.answers import build_messages, label_chunks, validate_answer
from app.embeddings import Embedder, embed_query
from app.limits import check_question_quota
from app.llm import AnswerGenerator, LLMProviderError, LLMTimeout
from app.models import AskLog, User
from app.retrieval import RELEVANCE_THRESHOLD, RetrievedChunk, search_chunks

logger = logging.getLogger(__name__)


class StatementOut(BaseModel):
    """One claim of the answer and the ids of the citations it rests on."""
    text: str
    citations: list[str]


class CitationOut(BaseModel):
    """One cited fragment. Everything but `id` comes from the database (AC-4.6). `username`,
    the owner, is only set for admins."""
    id: str
    source_type: Literal["batch", "session"]
    source_id: str
    start_ms: int
    end_ms: int
    start: str
    text: str
    username: str | None = None


class AskResponse(BaseModel):
    """The answer to a question. Without one, `answered` is false and both lists are empty."""
    answered: bool
    statements: list[StatementOut] = []
    citations: list[CitationOut] = []


DONT_KNOW = AskResponse(answered=False)


def format_time(ms: int) -> str:
    """Milliseconds as mm:ss, or h:mm:ss from one hour on (AC-3.3)."""
    minutes, seconds = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def _cite(label: str, chunk: RetrievedChunk, *, show_owner: bool) -> CitationOut:
    """The citation of one label, built from the chunk and never from the LLM's text."""
    return CitationOut(id=label, source_type=chunk.source_type, source_id=chunk.source_id,
                       start_ms=chunk.start_ms, end_ms=chunk.end_ms,
                       start=format_time(chunk.start_ms), text=chunk.text,
                       username=chunk.owner if show_owner else None)


def ask_question(db: Session, embedder: Embedder, generator: AnswerGenerator | None,
                 user: User, question: str, now: datetime) -> AskResponse:
    """Answer `question` from the recordings `user` may read. The step numbers are those of
    plan section 5. `now` is a parameter so tests can fix the day of the limit."""
    # Read before the first commit: afterwards SQLAlchemy would load the user again.
    username, is_admin = user.username, user.is_admin

    # Step 3: no LLM key configured (AC-6.2).
    if generator is None:
        raise HTTPException(status_code=503, detail="/ask is not available: no LLM is configured")

    # Step 4: the daily limit (AC-6.6). The question is recorded now, so it counts whatever
    # happens next, a 502 or 504 included (plan P2).
    check_question_quota(db, username, now)
    db.add(AskLog(username=username, asked_at=now))
    db.commit()

    # Step 5: search. None searches every user's chunks, so it is only for admins (AC-2.4).
    chunks = search_chunks(db, embed_query(embedder, question),
                           username=None if is_admin else username)
    # End the transaction the reads opened: the LLM can take 30 s, and its connection would
    # be out of the pool all that time. The chunks are plain objects, so they stay valid.
    db.commit()

    # Step 6: the best chunk decides whether to call the LLM (AC-2.5, AC-4.5).
    if not chunks or chunks[0].similarity < RELEVANCE_THRESHOLD:
        return DONT_KNOW

    # Step 7: the LLM. The errors' texts hold no transcript (app/llm.py), so they can be logged.
    system, user_message = build_messages(question, chunks)
    chunk_ids = [chunk.chunk_id for chunk in chunks]
    started = time.perf_counter()
    try:
        generated = generator.generate(system, user_message)
    except (LLMTimeout, LLMProviderError) as error:
        logger.warning("ask failed chunks=%s latency_ms=%d error=%s", chunk_ids,
                       (time.perf_counter() - started) * 1000, error)
        if isinstance(error, LLMTimeout):
            raise HTTPException(status_code=504, detail="The LLM took too long to answer") from error
        raise HTTPException(status_code=502, detail="The LLM provider failed") from error
    latency_ms = (time.perf_counter() - started) * 1000

    # Step 8: keep what can be trusted. Step 9: log ids and counts, never a text (AC-6.5).
    labelled = label_chunks(chunks)
    answer = validate_answer(generated.answer, set(labelled))
    logger.info("ask chunks=%s input_tokens=%d output_tokens=%d latency_ms=%d "
                "removed_citations=%d removed_statements=%d filtered=%d",
                chunk_ids, generated.input_tokens, generated.output_tokens, latency_ms,
                answer.removed_citations, answer.removed_statements, answer.filtered)
    if answer.filtered:   # AC-5.7
        logger.warning("ask: %d statement(s) removed, they contained the system prompt. "
                       "chunks=%s", answer.filtered, chunk_ids)

    # Each cited label once, in order of first use (a dict keeps the insertion order).
    cited = dict.fromkeys(label for s in answer.statements for label in s.citation_ids)
    return AskResponse(
        answered=answer.answered,
        statements=[StatementOut(text=s.text, citations=s.citation_ids)
                    for s in answer.statements],
        citations=[_cite(label, labelled[label], show_owner=is_admin) for label in cited])
