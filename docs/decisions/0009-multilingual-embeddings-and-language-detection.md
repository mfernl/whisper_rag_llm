# 0009 — Multilingual embeddings, language detection and 45 s chunks

- Status: Accepted
- Date: 2026-12-26
- Constitution: v4.5.0 → v4.6.0 (MINOR: section 1 changes the embedding model and Whisper's language setting, section 2 the memory numbers; specs 004 and 005 are updated in the same change)
- Changes: `app/embeddings.py`, `app/ingestion.py`, `app/main.py` (the Whisper call), `app/retrieval.py` (the threshold), the CI cache key, specs 005 and 006, `docs/architecture.md`

## Context
- `/ask` can only be right if the search finds the fragment with the answer. Spec 006 measured that before anything else (R1): four recordings, 20 answerable questions, five setups.
- The API transcribed everything as Spanish (`language="es"`) and embedded it with `all-MiniLM-L6-v2`, an English model. **That setup found the right fragment in the top 5 for 9 of the 20 questions.**
- No setup passed the gate (hit rate at 5 and MRR both at least 0.8), so the chunk size was tuned (AC-1.7). Full tables and limits: `specs/006-ask/spec.md` section 5.

| Setup | Whisper | Embedding model | Chunks | Hit@5 | MRR |
|---|---|---|---|---|---|
| 1 (before) | `es` | all-MiniLM-L6-v2 | 30 s | 0.45 | 0.23 |
| 2 | `es` | paraphrase-multilingual-MiniLM-L12-v2 | 30 s | 0.70 | 0.44 |
| 3 | `es` | multilingual-e5-small | 30 s | 0.65 | 0.52 |
| 4 | `translate` | all-MiniLM-L6-v2 | 30 s | 0.50 | 0.42 |
| 5 | `auto` | multilingual-e5-small | 30 s | 0.85 | 0.70 |
| **6 (chosen)** | **`auto`** | **multilingual-e5-small** | **45 s** | **0.95** | **0.81** |

## Decision
1. **Embeddings:** [`intfloat/multilingual-e5-small`](https://huggingface.co/intfloat/multilingual-e5-small), 384 numbers per vector, so the `Vector(384)` column doesn't change. Its model card asks for `"query: "` before questions and `"passage: "` before stored texts; `embed_query()` and `embed_passages()` add them.
   - **It searches across languages:** texts with the same meaning get similar vectors even in different languages, so a Spanish question finds an English fragment with no translation. The 5 Spanish questions on the English recording were all found in the top 5, four of them first. Some of these matches are weaker: the three lowest similarities of all 20 questions are among them (0.795 to 0.827).
2. **Whisper detects the language** (`language=None`) of each `/upload` and each `/broadcast` request.
3. **Chunks of about 45 s** instead of 30 s. Every size from 45 to 75 s gave similar results; 45 s keeps the citations the most precise.
4. **Relevance threshold 0.79**, the lowest similarity of a right chunk (0.795) rounded down.

## Alternatives
- **Setup 5 with 30 s chunks:** defensible, because all 5 fragments go to the LLM and their order matters less, but it misses the MRR gate.
- **Hybrid search (words + vectors):** could help with names and numbers. Not tried: the gate is passed and the deadline is close.
- **`translate`:** with `tiny` it lost 28-60 % of the Spanish speech.
- **The model in 16 bits, to save memory:** the whole model was about 10 times slower on the development CPU. With only its lookup tables in 16 bits the ranking and the speed were the same, but the API used more memory at rest (1216 MiB instead of 1033), so it was dropped without looking for the cause.

## Consequences
- **Data stored before this change is deleted and uploaded again.** Vectors of two models can't be compared, and English audio transcribed with `language="es"` is wrong text anyway. Only the development database has data (nothing is deployed), so no migration script is written.
- **Memory:** it still fits in 2 GiB, with less room: 1033 MiB at rest (577 with MiniLM) and a peak of 1852 MiB, temp file included, in a 30 MB upload (1379 before). About 200 MiB are left. The 2 GiB are our own setting (ADR 0007), not a limit of Cloud Run, so spec 010 can raise it. Details: `docs/architecture.md` section 10.
- **Word error rate:** unchanged, 0.419 on `vanilla.wav` (spec 004 AC-4.4).
- **Language detection can fail.** On 3-second pieces of the four recordings (the size of a `/broadcast` request) it was right 201 times out of 204. A wrong one gives a wrong text for those 3 seconds (spec 006 gap G12).
- **The threshold stops little:** 1 of the 4 unanswerable questions. e5's similarities are all high (0.79 to 0.90 here), so the LLM has to say "I don't know" to the rest; the live test (spec 006 T11) checks it.
- **The numbers are optimistic:** 20 questions, on read Wikipedia articles, and the chunk size was chosen with the same questions. RAGAS (spec 008) measures again.
