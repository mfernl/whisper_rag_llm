"""Real-time sessions kept in the database (spec 005 R2, plan section 4, ADR 0002).

A service module: the endpoints in main.py stay thin, and T7's sweeper can call the same
functions. Nothing here commits; the caller decides when, because a commit also releases
the row lock taken by get_owned_session(..., lock=True).
"""
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import RealTimeSession, RealTimeTranscription, User

SESSION_NOT_FOUND = "No se ha encontrado la sesión"
SESSION_NOT_OWNED = "No autorizado para operar en este canal"
SESSION_CLOSED = "La sesión está cerrada"


def get_owned_session(db: Session, session_id: str, user: User, *, lock: bool = False) -> RealTimeSession:
    """Return the user's session, read from the database (spec 005 AC-2.4).

    404 if it doesn't exist, 403 if it belongs to another user (spec 003 AC-3.5: usernames
    are compared, so a user who logs in again still owns the session).
    lock=True adds SELECT ... FOR UPDATE: the row stays locked until the caller's next
    commit or rollback, so a close and a request can't both act on an open session (plan
    section 4.2). A user who doesn't own the session also waits for the lock; harmless,
    the wait is short and the answer is still 403.
    """
    query = db.query(RealTimeSession).filter_by(session_id=session_id)
    if lock:
        # populate_existing: overwrite an object already in the session with the row just
        # read under the lock, instead of keeping its older values.
        query = query.with_for_update().populate_existing()
    session = query.one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail=SESSION_NOT_FOUND)
    if session.username != user.username:
        raise HTTPException(status_code=403, detail=SESSION_NOT_OWNED)
    return session


def require_open(session: RealTimeSession) -> None:
    """409 Conflict if the session is closed (spec 005 AC-2.5)."""
    if session.closed_at is not None:
        raise HTTPException(status_code=409, detail=SESSION_CLOSED)


def close_session(db: Session, session: RealTimeSession, closed_at: datetime) -> bool:
    """Set the session's close time, only if it is still open (plan section 4.3).

    Returns True if this call closed it, False if it was already closed. The condition
    "closed_at IS NULL" is part of the UPDATE, so closing is idempotent: when a request
    and T7's sweeper race on the same session, only one of them closes (and later ingests)
    it. Does not commit.
    """
    result = db.execute(
        update(RealTimeSession)
        .where(RealTimeSession.id == session.id, RealTimeSession.closed_at.is_(None))
        .values(closed_at=closed_at)
    )
    # The UPDATE bypasses the ORM: refresh the object so session.closed_at is current.
    db.refresh(session)
    return result.rowcount == 1


def store_request(db: Session, session_id: str, *, received_at: datetime,
                  audio_duration_ms: int, segments: list[dict]) -> RealTimeTranscription:
    """Add one realtime_transcription row (spec 005 AC-2.2). `segments` must already be in
    stored form (main.to_stored_segments). Does not commit."""
    row = RealTimeTranscription(
        session_id=session_id,
        received_at=received_at,
        audio_duration_ms=audio_duration_ms,
        segments=segments,
    )
    db.add(row)
    return row


def full_transcription(db: Session, session_id: str) -> str:
    """The session's text: every segment of every stored request, in received order
    (spec 005 AC-2.3), joined with spaces. The id breaks ties: two requests can get the
    same received_at on a clock with coarse resolution."""
    rows = (db.query(RealTimeTranscription)
            .filter_by(session_id=session_id)
            .order_by(RealTimeTranscription.received_at, RealTimeTranscription.id)
            .all())
    return " ".join(segment["text"] for row in rows for segment in row.segments)
