"""Spec 006 AC-1.3, AC-1.4: the metrics of the retrieval evaluation (plan section 2.3).

Pure functions, so no database, no model and no Docker: every input is written by hand.
A chunk is `(recording, start_ms, end_ms)`, as the evaluation script ranks them; the answer
key gives one `Expected` range per question (tasks T1: one range per question).
"""
import pytest

from evaluation.metrics import (Expected, first_hit_rank, hit_rate_at_k, is_hit,
                                mean_reciprocal_rank)

# The answer of a made-up question: recording r10, from second 25 to second 50.
EXPECTED = Expected("r10", 25_000, 50_000)

# The example of plan section 2.3: a hit at 1, a hit at 3, a miss, a hit at 2.
RANKS = [1, 3, None, 2]


class TestIsHit:

    @pytest.mark.parametrize("start_ms, end_ms", [
        (20_000, 30_000),   # starts before the range, ends inside it
        (45_000, 55_000),   # starts inside the range, ends after it
        (30_000, 40_000),   # the chunk is inside the range
        (0, 60_000),        # the range is inside the chunk
    ], ids=["overlaps start", "overlaps end", "chunk inside range", "range inside chunk"])
    def test_overlap_is_a_hit(self, start_ms, end_ms):
        """Spec 006 AC-1.3: a chunk of the expected recording whose time range overlaps the
        expected range is a hit, however the two ranges overlap."""
        assert is_hit(start_ms, end_ms, "r10", EXPECTED)

    def test_wrong_recording_is_not_a_hit(self):
        """Spec 006 AC-1.3: the right time range in another recording is not a hit
        ("r1" must not match "r10": the recordings are compared whole, not as substrings)."""
        assert not is_hit(20_000, 30_000, "r1", EXPECTED)

    @pytest.mark.parametrize("start_ms, end_ms", [
        (0, 10_000),        # entirely before the range
        (60_000, 70_000),   # entirely after the range
    ], ids=["before", "after"])
    def test_no_overlap_is_not_a_hit(self, start_ms, end_ms):
        """Spec 006 AC-1.3: a chunk of the right recording that doesn't overlap the expected
        range is not a hit."""
        assert not is_hit(start_ms, end_ms, "r10", EXPECTED)

    @pytest.mark.parametrize("start_ms, end_ms", [
        (15_000, 25_000),   # the chunk ends where the range starts
        (50_000, 60_000),   # the chunk starts where the range ends
    ], ids=["ends at range start", "starts at range end"])
    def test_touching_at_one_instant_is_not_a_hit(self, start_ms, end_ms):
        """Spec 006 AC-1.3 (plan section 2.3): touching at one instant is not an overlap; the
        chunk holds no audio of the expected range."""
        assert not is_hit(start_ms, end_ms, "r10", EXPECTED)


class TestFirstHitRank:

    def test_hit_in_first_place_is_rank_1(self):
        """Spec 006 AC-1.4: ranks count from 1, so a hit at the top is rank 1, not 0."""
        ranked = [("r10", 30_000, 40_000), ("r10", 0, 10_000)]

        assert first_hit_rank(ranked, EXPECTED) == 1

    def test_hit_in_second_place_is_rank_2(self):
        """Spec 006 AC-1.4: the rank is the 1-based position of the first chunk that is a
        hit (overlap, not equality with the expected range)."""
        ranked = [("r10", 0, 10_000), ("r10", 20_000, 30_000), ("r1", 25_000, 50_000)]

        assert first_hit_rank(ranked, EXPECTED) == 2

    def test_two_hits_give_the_rank_of_the_first(self):
        """Spec 006 AC-1.4: when the answer covers two chunks and both are retrieved, the
        rank is the position of the higher one."""
        ranked = [("r1", 0, 10_000), ("r10", 45_000, 55_000), ("r10", 60_000, 70_000),
                  ("r10", 20_000, 30_000)]

        assert first_hit_rank(ranked, EXPECTED) == 2

    def test_no_hit_is_none(self):
        """Spec 006 AC-1.4: no hit in the list gives None (a miss), not 0."""
        ranked = [("r1", 25_000, 50_000), ("r10", 0, 10_000), ("r10", 50_000, 60_000)]

        assert first_hit_rank(ranked, EXPECTED) is None

    def test_empty_ranking_is_none(self):
        """Spec 006 AC-1.4: an empty ranking (nothing retrieved) is a miss."""
        assert first_hit_rank([], EXPECTED) is None


class TestHitRateAtK:

    @pytest.mark.parametrize("k, expected_rate", [(1, 0.25), (3, 0.75), (5, 0.75)])
    def test_plan_example(self, k, expected_rate):
        """Spec 006 AC-1.4: hit rate at k is the share of questions whose first hit is in
        the top k; the miss counts in the total. 0.25 and 0.75 are exact in binary floating
        point, so == is safe here."""
        assert hit_rate_at_k(RANKS, k) == expected_rate

    def test_rank_equal_to_k_counts(self):
        """Spec 006 AC-1.4: "in the top k" includes place k itself (rank 3 at k = 3)."""
        assert hit_rate_at_k([3], 3) == 1.0

    def test_all_misses_is_zero(self):
        """Spec 006 AC-1.4: questions with no hit give 0, not an error."""
        assert hit_rate_at_k([None, None], 5) == 0.0

    def test_empty_list_raises(self):
        """Spec 006 AC-1.4 (tasks T2): no questions is a mistake in the run, so it raises a
        clear ValueError instead of dividing by zero."""
        with pytest.raises(ValueError):
            hit_rate_at_k([], 5)


class TestMeanReciprocalRank:

    def test_plan_example(self):
        """Spec 006 AC-1.4: MRR is the mean of 1/rank over all questions, 0 for a miss:
        (1 + 1/3 + 0 + 1/2) / 4 ≈ 0.458. 1/3 has no exact binary form, so approx."""
        assert mean_reciprocal_rank(RANKS) == pytest.approx((1 + 1 / 3 + 0 + 1 / 2) / 4)

    def test_all_first_is_one(self):
        """Spec 006 AC-1.4: the best possible MRR is 1, every right chunk at the top."""
        assert mean_reciprocal_rank([1, 1, 1]) == 1.0

    def test_all_misses_is_zero(self):
        """Spec 006 AC-1.4: questions with no hit give 0, not an error."""
        assert mean_reciprocal_rank([None, None]) == 0.0

    def test_empty_list_raises(self):
        """Spec 006 AC-1.4 (tasks T2): no questions raises a clear ValueError."""
        with pytest.raises(ValueError):
            mean_reciprocal_rank([])
