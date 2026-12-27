"""Spec 006 AC-1.5 to AC-1.8: compare the retrieval setups on the answer key (plan
section 2.4).

    python -m evaluation.retrieval_eval      (from the repo root)

Reads questions.json and segments/, no database and no Whisper. For each setup it embeds the
chunks and the questions, ranks every chunk for every question, prints the results as
Markdown tables and saves every rank and similarity in results/<date>.json. By hand: it needs
the real embedding models (the first run downloads two of them).
"""
import json
from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path

import numpy as np
from sentence_transformers import SentenceTransformer

from app.config import get_embeddings_cache_dir
from app.embeddings import Embedder, embed_texts
from app.ingestion import CHUNK_TARGET_MS, Chunk, batch_to_segments, build_chunks
from evaluation.metrics import Expected, first_hit_rank, hit_rate_at_k, mean_reciprocal_rank

EVALUATION_DIR = Path(__file__).parent
TOP_K = 5


@dataclass(frozen=True)
class Setup:
    """One way to configure the search (AC-1.5). Plain data: every setup runs the same code."""
    name: str
    whisper_mode: str      # which segments/<recording>.<mode>.json files to read
    model_name: str        # the embedding model
    query_prefix: str = ""
    passage_prefix: str = ""
    question_field: str = "question_es"
    chunk_ms: int = 30_000   # the size the API had when the five setups were compared


@dataclass(frozen=True)
class RankedChunk:
    """A chunk found for a question, with its similarity to it."""
    recording: str
    start_ms: int
    end_ms: int
    similarity: float


@dataclass(frozen=True)
class QuestionResult:
    """What one setup found for one question."""
    question_id: str
    answerable: bool
    language: str | None           # of the expected recording; None if unanswerable
    top: list[RankedChunk]         # the TOP_K nearest chunks, best first
    rank: int | None               # of the first hit; None = a miss, or unanswerable
    hit_similarity: float | None   # similarity of that first hit; None if there is none


# Setups 1 to 4 (AC-1.5). Setup 5 depends on their results: make_setup_5().
MINILM = "sentence-transformers/all-MiniLM-L6-v2"
SETUPS = [
    Setup("1", "es", MINILM),   # the API before ADR 0009
    Setup("2", "es", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"),
    # e5 was trained with these prefixes (its model card); without them it ranks worse.
    Setup("3", "es", "intfloat/multilingual-e5-small", "query: ", "passage: "),
    Setup("4", "translate", MINILM, question_field="question_en"),
]


def load_chunks(recording_ids: list[str], mode: str, chunk_ms: int) -> list[tuple[str, Chunk]]:
    """Every chunk of every recording in one Whisper mode, as (recording id, chunk), cut with
    the spec 005 code (AC-1.2). The id goes along because a chunk only has its times, and a
    hit needs the right recording too."""
    chunks = []
    for recording_id in recording_ids:
        path = EVALUATION_DIR / "segments" / f"{recording_id}.{mode}.json"
        exported = json.loads(path.read_text(encoding="utf-8"))
        for chunk in build_chunks(batch_to_segments(exported["segments"]), chunk_ms):
            chunks.append((recording_id, chunk))
    return chunks


def rank_chunks(question_vector: np.ndarray, chunk_vectors: np.ndarray,
                k: int) -> list[tuple[int, float]]:
    """The k chunks most similar to the question, best first, as (row in chunk_vectors,
    similarity).

    The vectors have length 1, so the dot product is the cosine similarity, and this gives
    the same ranking as pgvector's exact search in search_chunks() (plan P5).
    """
    similarities = chunk_vectors @ question_vector      # one number per chunk
    best_rows = np.argsort(-similarities)[:k]           # argsort is ascending, hence the minus
    return [(int(row), float(similarities[row])) for row in best_rows]


def evaluate_setup(setup: Setup, embedder: Embedder, answer_key: dict) -> list[QuestionResult]:
    """Ask every question of the answer key with one setup (AC-1.5). One result per question,
    in order, the unanswerable ones included.

    Every question searches all the recordings, as a user with several of them would, so it
    can wrongly find a chunk of another one.
    """
    languages = {r["id"]: r["language"] for r in answer_key["recordings"]}
    chunks = load_chunks(list(languages), setup.whisper_mode, setup.chunk_ms)
    chunk_vectors = embed_texts(embedder, [setup.passage_prefix + c.text for _, c in chunks])
    questions = answer_key["questions"]
    question_vectors = embed_texts(
        embedder, [setup.query_prefix + q[setup.question_field] for q in questions])

    results = []
    for question, question_vector in zip(questions, question_vectors):
        top = []
        for row, similarity in rank_chunks(question_vector, chunk_vectors, TOP_K):
            recording, chunk = chunks[row]
            top.append(RankedChunk(recording, chunk.start_ms, chunk.end_ms, similarity))

        language, rank = None, None
        if question["answerable"]:
            language = languages[question["recording"]]
            expected = Expected(question["recording"], round(question["start_s"] * 1000),
                                round(question["end_s"] * 1000))
            rank = first_hit_rank([(c.recording, c.start_ms, c.end_ms) for c in top], expected)
        hit_similarity = top[rank - 1].similarity if rank is not None else None
        results.append(QuestionResult(question["id"], question["answerable"], language, top,
                                      rank, hit_similarity))
    return results


def make_setup_5(results: list[tuple[Setup, list[QuestionResult]]]) -> Setup:
    """Setup 5: `auto` mode with the best embedding model of setups 1-4 (highest MRR, then
    hit rate at 5; plan section 2.4). It asks in Spanish like setups 1-3, even if setup 4
    wins: English questions are only for the translated text."""
    def score(result: tuple[Setup, list[QuestionResult]]) -> tuple[float, float]:
        ranks = answerable_ranks(result[1])
        return mean_reciprocal_rank(ranks), hit_rate_at_k(ranks, TOP_K)

    best, _ = max(results, key=score)
    return Setup("5", "auto", best.model_name, best.query_prefix, best.passage_prefix)


def suggest_threshold(results: list[QuestionResult]) -> float:
    """The highest threshold that keeps every hit: the lowest first-hit similarity among the
    answerable questions that have a hit (AC-1.8)."""
    return min(r.hit_similarity for r in results if r.hit_similarity is not None)


def answerable_ranks(results: list[QuestionResult], language: str | None = None) -> list[int | None]:
    """The ranks the metrics count: answerable questions, of one recording language if given."""
    return [r.rank for r in results
            if r.answerable and (language is None or r.language == language)]


def load_embedder(setup: Setup) -> SentenceTransformer:
    """The setup's real embedding model, kept in the API's cache folder."""
    return SentenceTransformer(setup.model_name, device="cpu",
                               cache_folder=get_embeddings_cache_dir())


def metrics_table(all_results: list[tuple[Setup, list[QuestionResult]]],
                  language: str | None = None) -> str:
    """The Markdown table of AC-1.6, for all questions or for one recording language."""
    lines = ["| Setup | Whisper | Embedding model | Chunks | Hit@1 | Hit@3 | Hit@5 | MRR | Missed |",
             "|---|---|---|---|---|---|---|---|---|"]
    for setup, results in all_results:
        ranks = answerable_ranks(results, language)
        hit_rates = " | ".join(f"{hit_rate_at_k(ranks, k):.2f}" for k in (1, 3, TOP_K))
        missed = ", ".join(r.question_id for r in results if r.answerable and r.rank is None
                           and (language is None or r.language == language))
        lines.append(f"| {setup.name} | {setup.whisper_mode} | {setup.model_name.split('/')[-1]} "
                     f"| {setup.chunk_ms // 1000} s | {hit_rates} | {mean_reciprocal_rank(ranks):.2f} | {missed or 'none'} |")
    return "\n".join(lines)


def threshold_table(all_results: list[tuple[Setup, list[QuestionResult]]]) -> str:
    """Per setup: the suggested threshold and how many unanswerable questions it stops before
    the LLM, because their best chunk is below it (AC-1.8)."""
    lines = ["| Setup | Suggested threshold | Unanswerable below it |", "|---|---|---|"]
    for setup, results in all_results:
        threshold = suggest_threshold(results)
        best = [r.top[0].similarity for r in results if not r.answerable]
        lines.append(f"| {setup.name} | {threshold:.3f} "
                     f"| {sum(s < threshold for s in best)} of {len(best)} |")
    return "\n".join(lines)


def main() -> None:
    answer_key = json.loads((EVALUATION_DIR / "questions.json").read_text(encoding="utf-8"))
    all_results = []
    for setup in SETUPS:   # one model in memory at a time
        print(f"Setup {setup.name}...")
        all_results.append((setup, evaluate_setup(setup, load_embedder(setup), answer_key)))
    setup_5 = make_setup_5(all_results)
    # Setup 6: setup 5 with the API's chunk size, tuned because no setup passed the gate
    # (AC-1.7, 2026-12-26). It is what the API runs since ADR 0009.
    setup_6 = replace(setup_5, name="6", chunk_ms=CHUNK_TARGET_MS)
    embedder = load_embedder(setup_5)
    for setup in (setup_5, setup_6):
        print(f"Setup {setup.name}...")
        all_results.append((setup, evaluate_setup(setup, embedder, answer_key)))

    print("\nAll recordings\n\n" + metrics_table(all_results))
    print("\nSpanish recordings\n\n" + metrics_table(all_results, "es"))
    print("\nEnglish recording\n\n" + metrics_table(all_results, "en"))
    print("\nThreshold\n\n" + threshold_table(all_results))

    output = EVALUATION_DIR / "results" / f"{date.today().isoformat()}.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps([{"setup": asdict(setup), "questions": [asdict(r) for r in results]}
                                  for setup, results in all_results], indent=2) + "\n",
                      encoding="utf-8", newline="\n")
    print(f"\nSaved {output}")


if __name__ == "__main__":
    main()
