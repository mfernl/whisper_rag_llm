"""The fixed queries of the agent over a user's recordings (spec 007 R3, plan section 4.4).

A recording is a batch (one /upload) or a real-time session. They live in two tables with
different columns, so one subquery gives both the same shape, and every question is asked to it.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import func, literal, null, select, tuple_, union_all
from sqlalchemy.orm import Session

from app.models import BatchTranscription, RealTimeSession, RealTimeTranscription

RecordingType = Literal["batch", "session"]
RecordingState = Literal["searchable", "open", "pending", "failed"]
RecordingOrder = Literal["newest", "oldest", "longest", "shortest"]

# How many recordings the LLM can read in one result (AC-3.2). The totals count all of them.
MAX_RECORDINGS = 20


@dataclass(frozen=True)
class Recording:
    """One batch or session. `date` is when it was uploaded or started (AC-3.5)."""
    type: RecordingType
    id: str
    owner: str
    date: datetime
    duration_ms: int
    state: RecordingState


@dataclass(frozen=True)
class FoundRecordings:
    """What a query found. The totals are about every recording that matches; `recordings` has
    only the first ones (AC-3.2)."""
    total: int
    total_duration_ms: int
    recordings: list[Recording]


def _state(type: str, closed_at: datetime | None, ingestion_status: str) -> RecordingState:
    """Whether a recording can be searched, and if not, why (AC-3.3)."""
    # A batch never has a closing date, so without one only a session is open.
    if type == "batch":
        if ingestion_status == "done":
            return "searchable"
        else:
            return ingestion_status
    elif type == "session":
        if closed_at is not None:
            if ingestion_status == "done":
                return "searchable"
            else:
                return ingestion_status
        else:
            return "open"


def _all_recordings(username: str | None):
    """The subquery: one row per recording, with the columns type, id, owner, date, duration_ms,
    closed_at and ingestion_status. None gives every user's, so only for an admin (AC-5.2)."""
    batches = select(literal("batch").label("type"),
                     BatchTranscription.batch_id.label("id"),
                     BatchTranscription.username.label("owner"),
                     BatchTranscription.received_at.label("date"),
                     BatchTranscription.audio_duration_ms.label("duration_ms"),
                     null().label("closed_at"),
                     BatchTranscription.ingestion_status.label("ingestion_status"))
    # As list_sources() in app/main.py: the outer join keeps a session without requests, with
    # duration 0, and grouping by the primary key lets us select its other columns.
    sessions = (select(literal("session").label("type"),
                       RealTimeSession.session_id.label("id"),
                       RealTimeSession.username.label("owner"),
                       RealTimeSession.created_at.label("date"),
                       func.coalesce(func.sum(RealTimeTranscription.audio_duration_ms), 0)
                           .label("duration_ms"),
                       RealTimeSession.closed_at.label("closed_at"),
                       RealTimeSession.ingestion_status.label("ingestion_status"))
                .outerjoin(RealTimeTranscription,
                           RealTimeTranscription.session_id == RealTimeSession.session_id)
                .group_by(RealTimeSession.id))
    if username is not None:   # in both halves
        batches = batches.where(BatchTranscription.username == username)
        sessions = sessions.where(RealTimeSession.username == username)
    return union_all(batches, sessions).subquery()


def _to_recording(row) -> Recording:
    """One row of the subquery as a Recording."""
    return Recording(type=row.type, id=row.id, owner=row.owner, date=row.date,
                     duration_ms=row.duration_ms,
                     state=_state(row.type, row.closed_at, row.ingestion_status))


def find_recordings(db: Session, *, username: str | None, start: datetime | None = None,
                    before: datetime | None = None, type: RecordingType | None = None,
                    order: RecordingOrder = "newest",
                    limit: int = MAX_RECORDINGS) -> FoundRecordings:
    """The recordings with start <= date < before and of that type: how many there are, how long
    they are in total, and the first `limit` of them in that order. A filter that is None is not
    used. username None finds every user's, so only pass None for an admin (AC-5.2)."""
    recordings = _all_recordings(username)
    conditions = []
    if start is not None:
        conditions.append(recordings.c.date >= start)
    if before is not None:
        conditions.append(recordings.c.date < before)
    if type is not None:
        conditions.append(recordings.c.type == type)

    # The totals have no limit, so they count the recordings that the list leaves out too. SUM
    # gives NULL when no row matches.
    total, duration_ms = db.execute(
        select(func.count(), func.coalesce(func.sum(recordings.c.duration_ms), 0))
        .select_from(recordings).where(*conditions)).one()

    orders = {"newest": recordings.c.date.desc(), "oldest": recordings.c.date.asc(),
              "longest": recordings.c.duration_ms.desc(),
              "shortest": recordings.c.duration_ms.asc()}
    # The id decides the ties, so the same question always gives the same list.
    rows = db.execute(select(recordings).where(*conditions)
                      .order_by(orders[order], recordings.c.id).limit(limit))

    # int(): PostgreSQL returns this SUM as a Decimal, which json.dumps() can't write.
    return FoundRecordings(total=total, total_duration_ms=int(duration_ms),
                           recordings=[_to_recording(row) for row in rows])


def get_recordings(db: Session, keys: set[tuple[RecordingType, str]], *,
                   username: str | None) -> dict[tuple[RecordingType, str], Recording]:
    """The recordings with these (type, id) pairs, by their pair. For the search tool, which knows
    where a fragment comes from but not how long that recording is. username as above."""
    if not keys:
        return {}
    recordings = _all_recordings(username)
    rows = db.execute(select(recordings)
                      .where(tuple_(recordings.c.type, recordings.c.id).in_(keys)))
    return {(row.type, row.id): _to_recording(row) for row in rows}
