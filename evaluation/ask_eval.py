"""Spec 006 AC-4.7: ask every evaluation question through the real API (tasks.md T11).

    docker compose up -d
    python -m evaluation.ask_eval      (from the repo root; needs ffmpeg)

By hand: it needs the API of compose.yaml running on this machine with ANTHROPIC_API_KEY, and
each run makes about 24 calls to Claude. Uploads the recordings of questions.json as the user
"evaluation" (only the first time), asks each question in Spanish, and writes:
- results/<date>-answers.json: answers, cited chunks, retrieved chunks and token counts;
- results/<date>-answers.md: the same to read, each statement next to the chunks it cites.

It judges nothing: a person reads the answers and decides if each chunk supports them.
"""
import io
import json
import os
import re
import secrets
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

import httpx2
from dotenv import load_dotenv
from pydub import AudioSegment

from app.auth import create_access_token
from app.database import SessionLocal, get_engine
from app.models import TranscriptionEmbeddings, User
from app.security import hash_password
from evaluation.metrics import Expected, first_hit_rank

EVALUATION_DIR = Path(__file__).parent
API_URL = "http://127.0.0.1:8000"
API_CONTAINER = "whisper_rag_service"
USERNAME = "evaluation"
CHOSEN_SETUP = "6"   # what the API runs since ADR 0009
# The line ask_question() logs after each LLM call (AC-6.5).
LOG_LINE = re.compile(r"ask chunks=\[(?P<chunks>[\d, ]*)\] input_tokens=(?P<input>\d+) "
                      r"output_tokens=(?P<output>\d+) latency_ms=(?P<latency>\d+) "
                      r"removed_citations=(?P<citations>\d+) "
                      r"removed_statements=(?P<statements>\d+) filtered=(?P<filtered>\d+)")


def parse_log(text: str) -> dict | None:
    """The numbers of the only /ask line in `text`. None if there is none: the best chunk was
    under the threshold, so the LLM was not called (AC-4.5)."""
    matches = list(LOG_LINE.finditer(text))
    if not matches:
        return None
    if len(matches) > 1:
        raise RuntimeError("two /ask calls at once: is someone else using the API?")
    found = matches[0]
    return {"chunk_ids": [int(i) for i in found["chunks"].split(",") if i.strip()],
            "input_tokens": int(found["input"]), "output_tokens": int(found["output"]),
            "latency_ms": int(found["latency"]), "removed_citations": int(found["citations"]),
            "removed_statements": int(found["statements"]), "filtered": int(found["filtered"])}


def hit_rank(question: dict, retrieved: list[dict]) -> int | None:
    """Rank of the first chunk /ask retrieved that holds the answer, with the rule of the
    retrieval evaluation (AC-1.3), so both can be compared (plan P5). None = missed, or
    unanswerable.

    Ranks and not the chunks themselves: Whisper writes a slightly different text for the
    uploaded .wav than for the .mp3 of the evaluation, so the chunks' edges move a little.
    """
    if not question["answerable"]:
        return None
    expected = Expected(question["recording"], round(question["start_s"] * 1000),
                        round(question["end_s"] * 1000))
    return first_hit_rank([(c["recording"], c["start_ms"], c["end_ms"]) for c in retrieved],
                          expected)


def auth_headers() -> dict:
    """A new token each time: they last 30 minutes, and the uploads can take a while."""
    return {"Authorization": f"Bearer {create_access_token(USERNAME)}"}


def ensure_user() -> None:
    """Create the evaluation user if it doesn't exist. Nobody knows its password: this script
    signs its own tokens with SECRET_KEY."""
    with SessionLocal() as db:
        if db.query(User).filter(User.username == USERNAME).first() is None:
            db.add(User(username=USERNAME, password=hash_password(secrets.token_urlsafe(32))))
            db.commit()


def upload_recordings(client: httpx2.Client, recordings: list[dict]) -> dict[str, str]:
    """Upload the recordings the user doesn't have yet; return {batch id: recording id}. A
    recording already there is recognised by its length in ms, different in each of them."""
    def stored() -> dict[int, dict]:
        response = client.get("/transcriptions", headers=auth_headers())
        response.raise_for_status()
        return {s["duration_ms"]: s for s in response.json()}

    durations = {}
    already = stored()
    for recording in recordings:
        audio = AudioSegment.from_file(EVALUATION_DIR / recording["file"])
        # /upload only takes .wav, 30 MB at most: 16 kHz mono, what Whisper uses anyway.
        audio = audio.set_channels(1).set_frame_rate(16000).set_sample_width(2)
        durations[len(audio)] = recording["id"]
        if len(audio) in already:
            continue
        print(f"Uploading {recording['id']}...", flush=True)
        wav = io.BytesIO()
        audio.export(wav, format="wav")
        response = client.put("/upload", params={"iWordDetection": False}, headers=auth_headers(),
                              files={"uploaded_file": (f"{recording['id']}.wav", wav.getvalue(),
                                                       "audio/wav")})
        response.raise_for_status()

    sources = {ms: source for ms, source in stored().items() if ms in durations}
    not_done = [durations[ms] for ms in durations
                if ms not in sources or sources[ms]["ingestion_status"] != "done"]
    if not_done:
        raise RuntimeError(f"not ingested: {', '.join(not_done)}")
    return {source["id"]: durations[ms] for ms, source in sources.items()}


def api_log_since(moment: datetime) -> str:
    """What the API printed since `moment`. It logs to stderr, hence both streams."""
    result = subprocess.run(["docker", "logs", "--since", moment.isoformat(), API_CONTAINER],
                            capture_output=True, text=True, encoding="utf-8", check=True)
    return result.stdout + result.stderr


def load_retrieved(chunk_ids: list[int], recording_of: dict[str, str]) -> list[dict]:
    """The chunks with those ids, in that order, as the retrieval evaluation writes them."""
    with SessionLocal() as db:
        rows = {row.id: row for row in db.query(TranscriptionEmbeddings)
                .filter(TranscriptionEmbeddings.id.in_(chunk_ids))}
        return [{"recording": recording_of[rows[i].batch_id], "start_ms": rows[i].start_time,
                 "end_ms": rows[i].end_time} for i in chunk_ids]


def ask(client: httpx2.Client, question: dict, recording_of: dict[str, str],
        evaluation_rank: int | None) -> dict:
    """Ask one question and put together the API's answer and its log line."""
    started = datetime.now(timezone.utc)
    response = client.post("/ask", json={"question": question["question_es"]},
                           headers=auth_headers())
    response.raise_for_status()
    body, call = response.json(), parse_log(api_log_since(started))
    retrieved = load_retrieved(call["chunk_ids"], recording_of) if call else None
    return {"question_id": question["id"], "answerable": question["answerable"],
            "question": question["question_es"], "expected_answer": question.get("answer"),
            "answered": body["answered"], "statements": body["statements"],
            "citations": [{"recording": recording_of[c["source_id"]], **c}
                          for c in body["citations"]],
            "llm_call": call, "retrieved": retrieved,
            "hit_rank": hit_rank(question, retrieved) if call else None,
            "evaluation_rank": evaluation_rank}


def reading_sheet(results: list[dict]) -> str:
    """The results as Markdown: each statement, then the text of every chunk cited."""
    lines = ["# End-to-end answers (spec 006 AC-4.7)", ""]
    for r in results:
        lines += [f"## {r['question_id']}. {r['question']}", "",
                  f"**Expected:** {r['expected_answer'] or 'I do not know (unanswerable)'}", ""]
        if not r["answered"]:
            why = ("the LLM found no answer in the chunks" if r["llm_call"]
                   else "under the threshold, LLM not called")
            lines += [f"**/ask:** I don't know ({why})", ""]
        for statement in r["statements"]:
            lines += [f"**/ask:** {statement['text']} [{', '.join(statement['citations'])}]", ""]
        for c in r["citations"]:
            lines += [f"> **{c['id']}**, {c['recording']} from {c['start']}: {c['text']}", ""]
    return "\n".join(lines)


def token_summary(results: list[dict]) -> str:
    """How many questions reached the LLM and the tokens they used (plan P4)."""
    calls = [r["llm_call"] for r in results if r["llm_call"]]
    if not calls:
        return "No question reached the LLM."
    lines = [f"{len(calls)} of {len(results)} questions reached the LLM."]
    for name in ("input_tokens", "output_tokens", "latency_ms"):
        values = [c[name] for c in calls]
        lines.append(f"{name}: min {min(values)}, mean {sum(values) / len(values):.0f}, "
                     f"max {max(values)}, total {sum(values)}")
    return "\n".join(lines)


def main() -> None:
    load_dotenv(EVALUATION_DIR.parent / ".env")
    os.environ["POSTGRES_HOST"] = "127.0.0.1"   # .env is written for inside compose
    get_engine()   # connects SessionLocal to the database
    answer_key = json.loads((EVALUATION_DIR / "questions.json").read_text(encoding="utf-8"))
    results_dir = EVALUATION_DIR / "results"
    evaluation = json.loads(sorted(results_dir.glob("????-??-??.json"))[-1]
                            .read_text(encoding="utf-8"))
    ranks = {q["question_id"]: q["rank"] for run in evaluation
                if run["setup"]["name"] == CHOSEN_SETUP for q in run["questions"]}

    ensure_user()
    with httpx2.Client(base_url=API_URL, timeout=600) as client:
        recording_of = upload_recordings(client, answer_key["recordings"])
        results = []
        for question in answer_key["questions"]:
            results.append(ask(client, question, recording_of, ranks[question["id"]]))
            print(f"{question['id']}: answered={results[-1]['answered']}", flush=True)

    output = results_dir / f"{date.today().isoformat()}-answers"
    output.with_suffix(".json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    output.with_suffix(".md").write_text(reading_sheet(results), encoding="utf-8", newline="\n")
    print(f"\n{token_summary(results)}\n\nSaved {output}.json and .md")


if __name__ == "__main__":
    main()
