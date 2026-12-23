"""Spec 006 AC-1.3, AC-1.4: the metrics of the retrieval evaluation (plan section 2.3).

Pure functions: no model, no database. A ranked chunk is `(recording, start_ms, end_ms)`,
best first; the answer key gives one `Expected` range per question. A rank is the 1-based
position of the first hit in the top 5, or None for a miss.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Expected:
    """Where a question's answer is: one recording and one time range, in milliseconds
    (the unit of the stored chunks)."""
    recording: str
    start_ms: int
    end_ms: int


def is_hit(chunk_start_ms: int, chunk_end_ms: int, chunk_recording: str,
           expected: Expected) -> bool:
    """AC-1.3: same recording AND the time ranges overlap. The overlap is the length of
    the shared part; touching at one instant gives 0, which is not a hit."""
    overlap_ms = min(chunk_end_ms, expected.end_ms) - max(chunk_start_ms, expected.start_ms)
    return chunk_recording == expected.recording and overlap_ms > 0


def first_hit_rank(ranked_chunks: list[tuple[str, int, int]], expected: Expected) -> int | None:
    """AC-1.4: the 1-based position of the first chunk that is a hit; None if none is."""
    for rank, (recording, start_ms, end_ms) in enumerate(ranked_chunks, start=1):
        if is_hit(start_ms, end_ms, recording, expected):
            return rank
    return None


def hit_rate_at_k(ranks: list[int | None], k: int) -> float:
    """AC-1.4: the share of questions whose first hit is in the top k (rank <= k)."""
    if len(ranks) == 0:
        raise ValueError("no questions to evaluate")
    count_at_k = 0
    for rank in ranks:
        if rank is not None and rank <= k:   # the None check first: None <= k raises
            count_at_k += 1
    return count_at_k / len(ranks)


def mean_reciprocal_rank(ranks: list[int | None]) -> float:
    """AC-1.4: the mean of 1/rank over all questions; a miss adds 0 but still counts in
    the total."""
    if len(ranks) == 0:
        raise ValueError("no questions to evaluate")
    total = 0.0
    for rank in ranks:
        if rank is not None:
            total += 1 / rank
    return total / len(ranks)
