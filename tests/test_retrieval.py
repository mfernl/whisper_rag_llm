"""Spec 006 R2: search_chunks() finds the nearest chunks the asker may read. Spec 007 R2:
the agent's filters by date and by recording.

The chunks are inserted directly with hand-picked unit vectors and the query vector is
passed straight in, so the expected order is known without any embedding model (plan
section 8).
"""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from app.dates import day_range_utc
from app.models import BatchTranscription, RealTimeSession, TranscriptionEmbeddings
from app.retrieval import RetrievedChunk, search_chunks


def vector(similarity):
    """Supports spec 006 AC-2.2: a unit vector whose cosine similarity to QUERY is
    `similarity`. QUERY lies on the first axis, so the first number is the similarity and
    the second one completes the length to 1."""
    v = np.zeros(384)
    v[0] = similarity
    v[1] = np.sqrt(1 - similarity ** 2)
    return v


QUERY = vector(1.0)


def add_batch(db_session, username, batch_id,
              received_at=datetime(2026, 12, 10, tzinfo=timezone.utc)):
    """Supports spec 006 R2: one stored /upload, for chunks to point to."""
    db_session.add(BatchTranscription(batch_id=batch_id, username=username,
                                      received_at=received_at,
                                      audio_duration_ms=300_000, segments=[]))
    db_session.flush()   # the source row first: the chunk's foreign key points to it


def add_chunk(db_session, similarity, text="a chunk", start_ms=0, end_ms=30_000, **source):
    """Supports spec 006 R2: one chunk of batch_id=... or session_id=..., at a known
    similarity to QUERY. Returns its id."""
    chunk = TranscriptionEmbeddings(embedding=vector(similarity), text=text,
                                    start_time=start_ms, end_time=end_ms, **source)
    db_session.add(chunk)
    db_session.flush()
    return chunk.id


@pytest.fixture
def batches(db_session, user, other_user):
    """Supports spec 006 R2: articuno and zapdos have one empty batch each."""
    add_batch(db_session, user.username, "articuno#B1")
    add_batch(db_session, other_user.username, "zapdos#B1")


class TestRanking:

    def test_five_nearest_in_order(self, db_session, user, batches):
        """Spec 006 AC-2.2: of 7 chunks, the 5 most similar come back, the best first. They
        are inserted in another order, so insertion order can't pass for ranking."""
        for similarity in (0.3, 0.9, 0.1, 0.7, 0.5, 0.8, 0.2):
            add_chunk(db_session, similarity, batch_id="articuno#B1")

        found = search_chunks(db_session, QUERY, username=user.username)

        assert [c.similarity for c in found] == pytest.approx([0.9, 0.8, 0.7, 0.5, 0.3])

    def test_k_limits_the_results(self, db_session, user, batches):
        """Spec 006 AC-2.2: k sets how many chunks come back."""
        for similarity in (0.3, 0.9, 0.7):
            add_chunk(db_session, similarity, batch_id="articuno#B1")

        found = search_chunks(db_session, QUERY, username=user.username, k=2)

        assert [c.similarity for c in found] == pytest.approx([0.9, 0.7])

    def test_fields_of_a_batch_and_a_session_chunk(self, db_session, user, batches, rt):
        """Spec 006 AC-2.2: a result has the chunk's id, text, times and similarity, and the
        type, id and owner of its source, for a batch and for a real-time session."""
        batch_chunk = add_chunk(db_session, 1.0, "from the upload", 1_000, 31_000,
                                batch_id="articuno#B1")
        session_chunk = add_chunk(db_session, 0.5, "from the session", 2_000, 32_000,
                                  session_id=rt.session_id)

        found = search_chunks(db_session, QUERY, username=user.username)

        assert found == [
            RetrievedChunk(chunk_id=batch_chunk, text="from the upload", source_type="batch",
                           source_id="articuno#B1", start_ms=1_000, end_ms=31_000,
                           similarity=pytest.approx(1.0), owner="articuno"),
            RetrievedChunk(chunk_id=session_chunk, text="from the session",
                           source_type="session", source_id=rt.session_id, start_ms=2_000,
                           end_ms=32_000, similarity=pytest.approx(0.5), owner="articuno"),
        ]


class TestOwnerFilter:

    def test_other_users_chunks_never_appear(self, db_session, user, other_user, batches):
        """Spec 006 AC-2.3: zapdos has 5 batch chunks and 1 session chunk identical to the
        query, articuno one weak chunk; articuno still gets their own. Enough to fill all 5
        places: a filter applied after LIMIT would leave articuno with nothing."""
        db_session.add(RealTimeSession(session_id="zapdos#S1", username=other_user.username))
        db_session.flush()
        for _ in range(5):
            add_chunk(db_session, 1.0, batch_id="zapdos#B1")
        add_chunk(db_session, 1.0, session_id="zapdos#S1")
        own = add_chunk(db_session, 0.1, batch_id="articuno#B1")

        found = search_chunks(db_session, QUERY, username=user.username)

        assert [c.chunk_id for c in found] == [own]

    def test_admin_searches_every_user(self, db_session, batches):
        """Spec 006 AC-2.4: username=None (an admin) returns chunks of two users, each with
        its owner."""
        add_chunk(db_session, 0.9, batch_id="zapdos#B1")
        add_chunk(db_session, 0.8, batch_id="articuno#B1")

        found = search_chunks(db_session, QUERY, username=None)

        assert [c.owner for c in found] == ["zapdos", "articuno"]

    def test_user_without_chunks_gets_an_empty_list(self, db_session, user, batches):
        """Spec 006 AC-2.5: a user with no chunks gets [], even if another user has some.
        (That /ask then skips the LLM is tested with the endpoint, T8.)"""
        add_chunk(db_session, 1.0, batch_id="zapdos#B1")

        assert search_chunks(db_session, QUERY, username=user.username) == []


# The day the filter tests ask for, 15 December 2026 in Madrid, as UTC limits.
START = datetime(2026, 12, 14, 23, tzinfo=timezone.utc)
BEFORE = datetime(2026, 12, 15, 23, tzinfo=timezone.utc)
INSIDE = START + timedelta(hours=10)
MICROSECOND = timedelta(microseconds=1)


def add_session(db_session, username, session_id, created_at):
    """Supports spec 007 R2: one real-time session started at created_at."""
    db_session.add(RealTimeSession(session_id=session_id, username=username,
                                   created_at=created_at))
    db_session.flush()


class TestDateAndRecordingFilters:
    """In every isolation test, 5 chunks identical to the query are outside the filter: enough
    to fill all 5 places, so a filter applied after LIMIT would return nothing."""

    def test_closer_chunks_of_another_day_never_appear(self, db_session, user):
        """Spec 007 AC-2.2: the 5 weaker chunks of the day come back, all 5 of them, and none
        of the 5 identical ones of the day before."""
        add_batch(db_session, user.username, "that day", INSIDE)
        add_batch(db_session, user.username, "day before", INSIDE - timedelta(days=1))
        for _ in range(5):
            add_chunk(db_session, 1.0, batch_id="day before")
        wanted = [add_chunk(db_session, s, batch_id="that day") for s in (0.5, 0.4, 0.3, 0.2, 0.1)]

        found = search_chunks(db_session, QUERY, username=user.username, start=START,
                              before=BEFORE)

        assert [c.chunk_id for c in found] == wanted

    @pytest.mark.parametrize("source_type", ["batch", "session"])
    def test_closer_chunks_of_another_recording_never_appear(self, db_session, user, source_type):
        """Spec 007 AC-2.2: with a recording, only its chunks come back. The batch and the
        session have the same id here, so this also checks that the type is used."""
        add_batch(db_session, user.username, "same id", INSIDE)
        add_session(db_session, user.username, "same id", INSIDE)
        other = "session_id" if source_type == "batch" else "batch_id"
        for _ in range(5):
            add_chunk(db_session, 1.0, **{other: "same id"})
        wanted = [add_chunk(db_session, s, **{f"{source_type}_id": "same id"})
                  for s in (0.5, 0.4, 0.3, 0.2, 0.1)]

        found = search_chunks(db_session, QUERY, username=user.username,
                              source=(source_type, "same id"))

        assert [c.chunk_id for c in found] == wanted

    def test_the_owner_filter_stays_with_the_others(self, db_session, user, other_user):
        """Spec 007 AC-2.2, AC-5.2: another user's identical chunks of the same day never
        appear, and naming their recording returns nothing. An admin does get them."""
        add_batch(db_session, user.username, "articuno#B1", INSIDE)
        add_batch(db_session, other_user.username, "zapdos#B1", INSIDE)
        for _ in range(5):
            add_chunk(db_session, 1.0, batch_id="zapdos#B1")
        own = add_chunk(db_session, 0.1, batch_id="articuno#B1")
        zapdos_recording = dict(source=("batch", "zapdos#B1"), start=START, before=BEFORE)

        by_day = search_chunks(db_session, QUERY, username=user.username, start=START,
                               before=BEFORE)

        assert [c.chunk_id for c in by_day] == [own]
        assert search_chunks(db_session, QUERY, username=user.username, **zapdos_recording) == []
        assert len(search_chunks(db_session, QUERY, username=None, **zapdos_recording)) == 5

    def test_date_and_recording_together(self, db_session, user):
        """Spec 007 AC-2.2: both filters apply: a recording of another day gives nothing."""
        add_batch(db_session, user.username, "day before", INSIDE - timedelta(days=1))
        add_chunk(db_session, 1.0, batch_id="day before")

        assert search_chunks(db_session, QUERY, username=user.username, start=START,
                             before=BEFORE, source=("batch", "day before")) == []

    @pytest.mark.parametrize("kind", ["batch", "session"])
    def test_the_limits_of_the_day(self, db_session, user, kind):
        """Spec 007 AC-3.5, AC-3.7: a batch counts by received_at and a session by created_at.
        `start` is inside the range and `before` is not."""
        moments = {"too early": START - MICROSECOND, "first": START,
                   "last": BEFORE - MICROSECOND, "too late": BEFORE}
        for name, moment in moments.items():
            if kind == "batch":
                add_batch(db_session, user.username, name, moment)
            else:
                add_session(db_session, user.username, name, moment)
            add_chunk(db_session, 0.9, **{f"{kind}_id": name})

        def found(**limits):
            return {c.source_id for c in search_chunks(db_session, QUERY,
                                                       username=user.username, **limits)}

        assert found(start=START, before=BEFORE) == {"first", "last"}
        assert found(start=START) == {"first", "last", "too late"}
        assert found(before=BEFORE) == {"too early", "first", "last"}

    def test_an_upload_just_after_local_midnight(self, db_session, user):
        """Spec 007 AC-3.7: an upload at 00:30 on the 15th in Madrid, still the 14th in UTC, is
        found on the 15th and not on the 14th."""
        madrid = ZoneInfo("Europe/Madrid")
        add_batch(db_session, user.username, "night", datetime(2026, 12, 15, 0, 30, tzinfo=madrid))
        add_chunk(db_session, 0.9, batch_id="night")

        def found_on(day):
            start, before = day_range_utc(day, day, madrid)
            return len(search_chunks(db_session, QUERY, username=user.username, start=start,
                                     before=before))

        assert (found_on(date(2026, 12, 14)), found_on(date(2026, 12, 15))) == (0, 1)

    def test_without_filters_every_day_and_recording(self, db_session, user):
        """Spec 007 AC-2.3: with no filter the 5 nearest come back whatever their date or
        recording, as /ask needs. (The tests of spec 006 above check the rest.)"""
        add_batch(db_session, user.username, "new", INSIDE)
        add_batch(db_session, user.username, "old", INSIDE - timedelta(days=300))
        add_session(db_session, user.username, "live", INSIDE - timedelta(days=30))
        for similarity, source in ((0.9, {"batch_id": "old"}), (0.8, {"session_id": "live"}),
                                   (0.7, {"batch_id": "new"}), (0.6, {"session_id": "live"}),
                                   (0.5, {"batch_id": "old"}), (0.4, {"batch_id": "new"})):
            add_chunk(db_session, similarity, **source)

        found = search_chunks(db_session, QUERY, username=user.username)

        assert [c.source_id for c in found] == ["old", "live", "new", "live", "old"]

    def test_a_result_has_the_date_of_its_recording(self, db_session, user):
        """Spec 007 AC-2.1, AC-3.5: the tool shows the date of each fragment's recording:
        received_at for a batch, created_at for a session."""
        add_batch(db_session, user.username, "uploaded", INSIDE)
        add_session(db_session, user.username, "live", BEFORE)
        add_chunk(db_session, 0.9, batch_id="uploaded")
        add_chunk(db_session, 0.8, session_id="live")

        found = search_chunks(db_session, QUERY, username=user.username)

        assert [c.source_date for c in found] == [INSIDE, BEFORE]
