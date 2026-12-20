"""Real-time sessions kept in the database (spec 005 R2, plan section 4, ADR 0002).

A service module: the endpoints in main.py stay thin, and the sweeper calls the same
functions. Most functions don't commit; the caller decides when, because a commit also
releases the row lock taken by get_owned_session(..., lock=True). The two that commit say
so: require_active() (its close must survive the 409 that follows) and
close_expired_sessions() (one commit per session, the sweeper's unit of work).

Expiry (plan section 4.1): a session's deadline is its last request (or its creation, if
it has none) + RTSESSION_EXP seconds. It is derived, never stored, so each stored request
moves it forward by itself (sliding expiration, AC-2.2). Every function that decides
"expired" takes `now` (clock injection), so tests pass fixed times.
"""
import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import RealTimeSession, RealTimeTranscription, User

SESSION_NOT_FOUND = "Session not found"
SESSION_NOT_OWNED = "Not allowed to use this session"
SESSION_CLOSED = "The session is closed"

RTSESSION_EXP = 3600         # seconds without requests before a session expires (AC-2.6)
SWEEP_INTERVAL_SECS = 60     # pause between sweeper passes (plan P5)

logger = logging.getLogger(__name__)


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
    and the sweeper race on the same session, only one of them closes (and later ingests)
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


def session_deadline(db: Session, session: RealTimeSession) -> datetime:
    """When the session expires: its last request's received time, or its creation time
    if it has no requests, + RTSESSION_EXP seconds (spec 005 AC-2.6). One index lookup on
    (session_id, received_at)."""
    last_request = (db.query(func.max(RealTimeTranscription.received_at))
                    .filter_by(session_id=session.session_id).scalar())
    return (last_request or session.created_at) + timedelta(seconds=RTSESSION_EXP)


def close_if_expired(db: Session, session: RealTimeSession, now: datetime) -> bool:
    """Close the session at its deadline if it is open and `now` has reached it (spec 005
    AC-2.6, AC-2.7). The close time is the deadline, not `now`: the session ended when it
    went idle, not when someone noticed. Returns True if this call closed it. Does not
    commit."""
    if session.closed_at is not None:
        return False
    deadline = session_deadline(db, session)
    if now < deadline:
        return False
    return close_session(db, session, deadline)


def require_active(db: Session, session: RealTimeSession, now: datetime) -> None:
    """For a request that touches the session (spec 005 AC-2.5, AC-2.7): an expired, still
    open session is closed first; then a closed session gets 409.

    COMMITS the close before raising: the HTTPException makes get_db close the database
    session, which rolls back whatever is not committed. The commit also releases the
    row lock, which is fine because the request ends here.
    """
    if close_if_expired(db, session, now):
        db.commit()
    require_open(session)


def close_expired_sessions(db: Session, now: datetime) -> list[str]:
    """Close every open session whose deadline is at or before `now`, at its deadline
    (spec 005 AC-2.6). Returns the session_ids this call closed (T8 ingests them).

    One query finds the candidates (open sessions only, so few rows). Then each one is
    locked, its deadline read again, and closed: a /broadcast that stored a request after
    the first query moved the deadline, and the second check sees it. COMMITS after each
    session, which releases its lock at once.
    """
    last_request = (select(func.max(RealTimeTranscription.received_at))
                    .where(RealTimeTranscription.session_id == RealTimeSession.session_id)
                    .scalar_subquery())   # correlated: one value per rt_session row
    last_activity = func.coalesce(last_request, RealTimeSession.created_at)
    candidate_ids = db.scalars(
        select(RealTimeSession.id).where(
            RealTimeSession.closed_at.is_(None),
            last_activity <= now - timedelta(seconds=RTSESSION_EXP),
        )
    ).all()

    closed = []
    for row_id in candidate_ids:
        session = (db.query(RealTimeSession).filter_by(id=row_id)
                   .with_for_update().populate_existing().one())
        if close_if_expired(db, session, now):
            closed.append(session.session_id)
        db.commit()
    return closed


async def sweep_forever(sweep: Callable[[], object],
                        interval_secs: float = SWEEP_INTERVAL_SECS) -> None:
    """The sweeper (spec 005 AC-2.6, plan section 4.3): call `sweep` now, then every
    interval_secs, until the task is cancelled (lifespan does it at shutdown).

    The first pass runs at once, which closes the sessions that expired while the API was
    down. `sweep` blocks (database, and MiniLM from T8), so it runs in a worker thread
    (asyncio.to_thread) and the event loop keeps serving requests. A failing pass is
    logged and the loop goes on: one bad pass (e.g. the database restarting) must not
    stop expiry for good. `except Exception` does not catch asyncio.CancelledError (a
    BaseException), so cancelling still stops the loop.
    """
    while True:
        try:
            await asyncio.to_thread(sweep)
        except Exception:
            logger.exception("Session sweep failed; the next pass will try again")
        await asyncio.sleep(interval_secs)
