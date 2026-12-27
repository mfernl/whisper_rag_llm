"""Limits on what a user can send (spec 005 R4, plan section 3; constitution section 5,
upload limits).

T10: the size of one file. T11: the daily audio quota per user. Spec 006 T9: the daily limit
of questions.
"""
from datetime import datetime, timezone

from fastapi import HTTPException, UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import AskLog, BatchTranscription, RealTimeSession, RealTimeTranscription

# MB = 10^6 bytes (plan P4), the unit people read in the error and in the OpenAPI text.
# /upload: one whole recording. 30 MB (raised from 25 on 2026-12-20) is the most that fits
# under Cloud Run's 32 MiB HTTP/1 request limit with room for the multipart overhead.
MAX_UPLOAD_BYTES = 30 * 1000 * 1000
MAX_BROADCAST_BYTES = 2 * 1000 * 1000    # /broadcast: one chunk of a real-time session

MINUTE_MS = 60 * 1000
# Audio per user and UTC calendar day, batch and real-time together (AC-4.2, spec Q2).
DAILY_AUDIO_LIMIT_MS = 60 * MINUTE_MS
# Questions per user and UTC calendar day, admins too: each one can cost an LLM call
# (spec 006 AC-6.6, Q10).
DAILY_QUESTION_LIMIT = 100


def check_size(upload: UploadFile, limit: int) -> None:
    """413 if the file is larger than `limit` bytes, or if its size is unknown (spec 005
    AC-4.1).

    Call it before `await upload.read()`. By then Starlette has written the file to a
    SpooledTemporaryFile (at most 1 MB in memory, the rest on disk) and set
    `upload.size`, so the check costs nothing and a big file never gets into memory.
    What it can't prevent: the bytes were already received and spooled (spec gap G3).
    `size` can be None by the constructor's signature; rejecting it is the safe side.
    """
    if upload.size is None or upload.size > limit:
        raise HTTPException(
            status_code=413,   # Content Too Large (RFC 9110, section 15.5.14)
            detail=f"File too large: the limit is {limit // 1_000_000} MB",
        )


def start_of_utc_day(now: datetime) -> datetime:
    """00:00 UTC of the UTC day `now` falls in. Converted to UTC first: 00:30 in Madrid
    (UTC+1) is still 23:30 of the previous UTC day."""
    return now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def audio_used_today(db: Session, username: str, now: datetime) -> int:
    """Milliseconds of audio `username` has sent since the start of `now`'s UTC day:
    their batches plus their real-time requests (spec 005 AC-4.2, plan section 3.2).

    Computed from the stored rows, so it survives restarts and needs no reset at
    midnight: the day is only the `received_at` filter. Postgres does the sum and
    returns one number per query; COALESCE turns the NULL of a SUM over no rows into 0.
    `now` is a parameter so tests can pick the day (plan section 4).
    """
    since = start_of_utc_day(now)
    batch_ms = (db.query(func.coalesce(func.sum(BatchTranscription.audio_duration_ms), 0))
                .filter(BatchTranscription.username == username,
                        BatchTranscription.received_at >= since)
                .scalar())
    # Real-time requests have no username: it is on their session.
    realtime_ms = (db.query(func.coalesce(func.sum(RealTimeTranscription.audio_duration_ms), 0))
                   .select_from(RealTimeTranscription)
                   .join(RealTimeSession,
                         RealTimeTranscription.session_id == RealTimeSession.session_id)
                   .filter(RealTimeSession.username == username,
                           RealTimeTranscription.received_at >= since)
                   .scalar())
    return batch_ms + realtime_ms


def check_quota(db: Session, username: str, new_audio_ms: int, now: datetime) -> None:
    """429 if `new_audio_ms` more would take `username` over the daily limit (spec 005
    AC-4.2). Exactly the limit is allowed.

    Call it after decoding (the duration is known) and before transcribing, so a user
    over the quota costs no Whisper run. Two requests of one user at the same moment can
    both pass and go a little over the limit (spec gap G6, accepted in plan section 3.2).
    """
    if audio_used_today(db, username, now) + new_audio_ms > DAILY_AUDIO_LIMIT_MS:
        raise HTTPException(
            status_code=429,   # Too Many Requests (RFC 6585, section 4)
            detail=(f"Daily audio quota exceeded: the limit is "
                    f"{DAILY_AUDIO_LIMIT_MS // MINUTE_MS} minutes of audio per UTC day"),
        )


def questions_asked_today(db: Session, username: str, now: datetime) -> int:
    """How many questions `username` has asked since the start of `now`'s UTC day (spec 006
    AC-6.6). Counted from the ask_log rows, for the same reasons as audio_used_today()."""
    return (db.query(func.count(AskLog.id))
            .filter(AskLog.username == username, AskLog.asked_at >= start_of_utc_day(now))
            .scalar())


def check_question_quota(db: Session, username: str, now: datetime) -> None:
    """429 if `username` has already asked today's DAILY_QUESTION_LIMIT questions (spec 006
    AC-6.6). Call it before any work, then store the question's AskLog row. Two questions at
    the same moment can both pass (spec 006 gap G11, as with the audio quota)."""
    if questions_asked_today(db, username, now) >= DAILY_QUESTION_LIMIT:
        raise HTTPException(
            status_code=429,   # Too Many Requests (RFC 6585, section 4)
            detail=(f"Daily question limit reached: the limit is {DAILY_QUESTION_LIMIT} "
                    f"questions per UTC day"),
        )
