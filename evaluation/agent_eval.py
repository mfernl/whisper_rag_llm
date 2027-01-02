"""Spec 007 AC-6.4: ask the evaluation questions to the agent (tasks.md T10, plan section 7).

    python -m evaluation.agent_eval      (from the repo root; needs Docker)

By hand: it needs ANTHROPIC_API_KEY, in .env or in the terminal, and each run makes about 100 calls
to Claude. It starts a throwaway PostgreSQL, loads the exported segments with the fixed dates of
agent_questions.json, and asks:
- the 12 new questions to the agent;
- the 24 questions of spec 006 to the agent and to /ask, over the same chunks (plan P2).
The development database is never used. It writes:
- results/<date>-agent.json: answers, citations, tool calls, tokens and time;
- results/<date>-agent.md: the same to read, each statement next to what it cites.
A second run on the same day is <date>-agent-2.

The script checks the tools and the dates. A person reads the answers and decides if they are right.
"""
import json
import os
import secrets
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from fastapi import HTTPException
from sqlalchemy.orm import Session
from testcontainers.community.postgres import PostgresContainer

from app import database
from app.agent import ToolStep, ask_agent
from app.agent_llm import AgentLLM, LLMStep, load_agent_llm
from app.ask import ask_question, format_time
from app.config import get_llm_model
from app.embeddings import Embedder, load_embedding_model
from app.ingestion import BatchSource, SessionSource, ingest
from app.llm import AnswerGenerator, GeneratedAnswer, load_answer_generator
from app.models import BatchTranscription, RealTimeSession, RealTimeTranscription, User
from app.security import hash_password

EVALUATION_DIR = Path(__file__).parent
RESULTS_DIR = EVALUATION_DIR / "results"
USERNAME = "evaluation"
# USD per million tokens of claude-haiku-5-5 (ADR 0008).
INPUT_PRICE, OUTPUT_PRICE = 0.10, 0.50


# --- The questions and the expected tools and dates ---

def load_questions(key: dict) -> list[dict]:
    """The 12 questions of `key`, and then the 24 of spec 006 in the same form. Those name no date,
    so the right tool is a search without one."""
    old = json.loads((EVALUATION_DIR / "questions.json").read_text(encoding="utf-8"))
    return key["questions"] + [
        {"id": q["id"], "kind": "old" if q["answerable"] else "old_unanswerable",
         "question": q["question_es"], "answer": q.get("answer"), "tools": ["search_transcript"],
         "date_from": None, "date_to": None, "recording": q.get("recording")}
        for q in old["questions"]]


def find_problems(question: dict, steps: list[ToolStep], labels: dict[str, str],
                  today: date) -> list[str]:
    """What is wrong in the tools and dates of a run (AC-6.4). An empty list means right.

    - Every expected tool was used. An extra query_metadata is allowed, because it only looks
      recordings up; an extra search isn't.
    - Every call of an expected tool had the expected dates. A search inside the right recording
      needs no date.
    - query_metadata had an expected type: with `batch`, sessions are not counted.
    - The search of a two-step question was limited to the recording found in the first step.
    A call with an error ran no query, so it doesn't count. `labels` says which recording is "s1".
    """
    def dates(source: dict) -> tuple[str | None, str | None]:
        """No recording is from the future, so a limit of today or later limits nothing."""
        end = source.get("date_to")
        return source.get("date_from"), None if end and end >= today.isoformat() else end

    ran = [step for step in steps if step.error is None]
    used = {step.tool for step in ran}
    problems = [f"{tool} was not used" for tool in question["tools"] if tool not in used]
    if "search_transcript" in used and "search_transcript" not in question["tools"]:
        problems.append("search_transcript was not needed")

    for step in ran:
        if step.tool not in question["tools"]:
            continue
        recording = step.arguments.get("recording")
        in_right_recording = False
        if recording is not None:
            in_right_recording = labels[recording] == question["recording"]
            if not in_right_recording:
                problems.append(f"searched in {labels[recording]}, not in {question['recording']}")
                continue
        elif step.tool == "search_transcript" and "query_metadata" in question["tools"]:
            problems.append(f"searched in every recording, not in {question['recording']}")
            continue

        found = dates(step.arguments)
        if found != dates(question) and not (in_right_recording and found == (None, None)):
            start, end = (step.arguments.get(name) or "none" for name in ("date_from", "date_to"))
            problems.append(f"{step.tool} used the dates {start} to {end}")
        if step.tool == "query_metadata" and step.arguments.get("type") not in question["types"]:
            problems.append(f"query_metadata used the type {step.arguments.get('type')}")
    return problems


# --- What each question costs ---

class MeteredAgentLLM:
    """An AgentLLM that counts the calls and the tokens of another one, and keeps what it read.
    Decorator pattern: the agent doesn't notice it, so nothing in app/ changes to be measured."""

    def __init__(self, llm: AgentLLM):
        self._llm = llm
        self.reset()

    def reset(self) -> None:
        """Before each question."""
        self.llm_calls = self.forced_calls = self.input_tokens = self.output_tokens = 0
        self.messages = []   # of the last call: they have all the ones before

    def next_step(self, messages: list, *, allow_tools: bool, timeout: float,
                  force_tool: bool = False) -> LLMStep:
        self.messages = list(messages)
        # Before the call: a question that needed the second try counts, also if that call fails.
        self.forced_calls += force_tool
        step = self._llm.next_step(messages, allow_tools=allow_tools, timeout=timeout,
                                   force_tool=force_tool)
        self.llm_calls += 1
        self.input_tokens += step.input_tokens
        self.output_tokens += step.output_tokens
        return step

    def labels(self, recording_of_day: dict[str, str]) -> dict[str, str]:
        """Which recording each label of the run is, such as {"s1": "r3"}. The response has only the
        labels it cites, so this reads the tool results. They show no id, but the day is enough:
        each recording has its own (AC-6.3)."""
        labels = {}
        for message in self.messages:
            if message.type != "tool" or message.status == "error":
                continue
            result = json.loads(message.content)
            for fragment in result.get("fragments", []):
                labels[fragment["recording"]] = recording_of_day[fragment["recorded"]]
            for recording in result.get("recordings", []):
                labels[recording["id"]] = recording_of_day[recording["date"][:10]]
        return labels


class MeteredGenerator:
    """The same for the LLM of /ask."""

    def __init__(self, generator: AnswerGenerator):
        self._generator = generator
        self.reset()

    def reset(self) -> None:
        self.llm_calls = self.input_tokens = self.output_tokens = 0

    def generate(self, system: str, user: str) -> GeneratedAnswer:
        generated = self._generator.generate(system, user)
        self.llm_calls += 1
        self.input_tokens += generated.input_tokens
        self.output_tokens += generated.output_tokens
        return generated


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * INPUT_PRICE + output_tokens * OUTPUT_PRICE) / 1_000_000


# --- The throwaway database ---

@contextmanager
def throwaway_database():
    """An empty, migrated PostgreSQL that is deleted at the end, as the tests have (conftest.py).
    SessionLocal is connected to it."""
    if database._engine is not None:   # it could be the development one
        raise RuntimeError("the app is already connected to a database")
    with PostgresContainer("pgvector/pgvector:0.8.7-pg18-bookworm", username=USERNAME,
                           password=secrets.token_hex(16), dbname=USERNAME) as postgres:
        os.environ.update(POSTGRES_USERNAME=postgres.username, POSTGRES_PASSWORD=postgres.password,
                          POSTGRES_DB=postgres.dbname,
                          POSTGRES_HOST=postgres.get_container_host_ip(),
                          POSTGRES_PORT=str(postgres.get_exposed_port(5432)))
        command.upgrade(Config(EVALUATION_DIR.parent / "alembic.ini"), "head")
        try:
            yield
        finally:
            database.get_engine().dispose()


def store_recordings(db: Session, embedder: Embedder, recordings: list[dict],
                     segments_dir: Path) -> User:
    """Create the user and store the recordings with their fixed dates, through the real ingest().
    Ids such as "evaluation#r1" say which recording a citation is."""
    user = User(username=USERNAME, password=hash_password(secrets.token_urlsafe(32)))
    db.add(user)
    db.commit()
    for recording in recordings:
        exported = json.loads((segments_dir / f"{recording['id']}.auto.json")
                              .read_text(encoding="utf-8"))
        source_id = f"{USERNAME}#{recording['id']}"
        recorded_at = datetime.fromisoformat(recording["recorded_at"])
        content = {"audio_duration_ms": recording["duration_ms"], "segments": exported["segments"]}
        if recording["type"] == "batch":
            row = BatchTranscription(batch_id=source_id, username=USERNAME,
                                     received_at=recorded_at, **content)
            source = BatchSource(source_id)
            db.add(row)
        else:
            # Closed when its audio ends. The whole audio is one request, received at the start,
            # so the times of its segments don't move.
            row = RealTimeSession(
                session_id=source_id, username=USERNAME, created_at=recorded_at,
                closed_at=recorded_at + timedelta(milliseconds=recording["duration_ms"]))
            source = SessionSource(source_id)
            db.add(row)
            db.flush()   # the request needs its session to exist
            db.add(RealTimeTranscription(session_id=source_id, received_at=recorded_at, **content))
        db.commit()
        ingest(db, embedder, source)
        if row.ingestion_status != "done":
            raise RuntimeError(f"{recording['id']} was not ingested")
    return user


# --- The run ---

def _measured(meter: MeteredAgentLLM | MeteredGenerator, ask: Callable) -> dict:
    """The answer of ask() as plain data, with what it cost. A 502 or a 504 is a result too: the
    other questions must not be lost."""
    meter.reset()
    started = time.perf_counter()
    try:
        body, error = ask().model_dump(mode="json"), None
    except HTTPException as failure:
        body = {"answered": None, "statements": [], "citations": []}
        error = f"{failure.status_code}: {failure.detail}"
    return {"error": error, **body, "llm_calls": meter.llm_calls,
            "input_tokens": meter.input_tokens, "output_tokens": meter.output_tokens,
            "seconds": round(time.perf_counter() - started, 1)}


def evaluate(db: Session, embedder: Embedder, agent_llm: AgentLLM, generator: AnswerGenerator,
             user: User, key: dict, questions: list[dict],
             save: Callable[[list[dict]], None]) -> list[dict]:
    """Ask every question to the agent, and the old ones to /ask too. save() gets the results after
    each question, so a crash doesn't lose the answers already paid."""
    agent_meter, ask_meter = MeteredAgentLLM(agent_llm), MeteredGenerator(generator)
    zone, now = ZoneInfo(key["time_zone"]), datetime.fromisoformat(key["now"])
    recording_of_day = {
        datetime.fromisoformat(r["recorded_at"]).astimezone(zone).date().isoformat(): r["id"]
        for r in key["recordings"]}

    results = []
    for question in questions:
        text = question["question"]
        agent = _measured(agent_meter,
                          lambda: ask_agent(db, embedder, agent_meter, user, text, zone, now))
        agent["forced_calls"] = agent_meter.forced_calls
        agent["labels"] = agent_meter.labels(recording_of_day)
        if agent["error"] is None:
            agent["problems"] = find_problems(question, [ToolStep(**s) for s in agent["steps"]],
                                              agent["labels"], now.astimezone(zone).date())
        else:
            agent |= {"steps": [], "problems": ["the run failed"]}
        ask = None
        if question["kind"].startswith("old"):
            ask = _measured(ask_meter,
                            lambda: ask_question(db, embedder, ask_meter, user, text, now))
        results.append({"question_id": question["id"], "kind": question["kind"], "question": text,
                        "expected_answer": question["answer"], "agent": agent, "ask": ask})
        save(results)
    return results


# --- The two files ---

def _step_line(step: dict, labels: dict[str, str]) -> str:
    """One tool call in one line, with the name of the recording behind a label."""
    arguments = " ".join(
        f"{name}={value} ({labels.get(value, 'unknown')})" if name == "recording"
        else f"{name}={value}" for name, value in step["arguments"].items())
    return f"- {step['tool']} {arguments}: {step['error'] or str(step['results']) + ' results'}"


def _citation_line(citation: dict) -> str:
    """One citation in one line. Those of /ask have no `kind`, because they are all fragments."""
    kind = citation.get("kind", "fragment")
    if kind == "query":
        return (f"> **{citation['id']}**, {citation['date_from'] or 'always'} to "
                f"{citation['date_to'] or 'now'}: {citation['total_recordings']} recordings, "
                f"{format_time(citation['total_duration_ms'])}"
                + (f", only {citation['type']}" if citation["type"] else ""))
    recording = citation["source_id"].split("#")[1]
    if kind == "recording":
        return (f"> **{citation['id']}**, {recording}: {citation['source_type']} of "
                f"{citation['created_at']}, {format_time(citation['duration_ms'])}, "
                f"{citation['state']}")
    return f"> **{citation['id']}**, {recording} from {citation['start']}: {citation['text']}"


def _answer_lines(name: str, answer: dict) -> list[str]:
    """What one of the two answered, and then everything it cites."""
    if answer["error"]:
        return [f"**{name}:** failed, {answer['error']}", ""]
    lines = [f"**{name}:** {s['text']} [{', '.join(s['citations'])}]" for s in answer["statements"]]
    cited = [_citation_line(citation) for citation in answer["citations"]]
    return [line for text in (lines or [f"**{name}:** I don't know"]) + cited
            for line in (text, "")]


def reading_sheet(results: list[dict]) -> str:
    """The results as Markdown, to read each answer next to the expected one and to what it
    cites."""
    lines = ["# Answers of the agent (spec 007 AC-6.4)", "", summary(results), ""]
    for r in results:
        agent = r["agent"]
        verdict = f"wrong: {'; '.join(agent['problems'])}" if agent["problems"] else "right"
        lines += [f"## {r['question_id']}. {r['question']}", "",
                  f"**Expected:** {r['expected_answer'] or 'I do not know (unanswerable)'}", "",
                  f"**Tools and dates:** {verdict}", ""]
        if agent["forced_calls"]:
            lines += [f"**Forced calls:** {agent['forced_calls']}, because the LLM first answered "
                      "without using a tool (AC-1.4)", ""]
        lines += [*[_step_line(step, agent["labels"]) for step in agent["steps"]], "",
                  *_answer_lines("Agent", agent)]
        if r["ask"] is not None:
            lines += _answer_lines("/ask", r["ask"])
    return "\n".join(lines)


def summary(results: list[dict]) -> str:
    """The parts of the gate (AC-6.5) that need no reader, and what the questions cost by number of
    tool calls, for the table of spec R4."""
    new = [r["agent"] for r in results if not r["kind"].startswith("old")]
    unanswerable = [r for r in results if r["kind"] == "old_unanswerable"]
    silent = {name: sum(r[name]["answered"] is False for r in unanswerable)
              for name in ("agent", "ask")}
    forced = sum(r["agent"]["forced_calls"] > 0 for r in results)
    lines = [f"New questions, right tools and dates: {sum(not a['problems'] for a in new)} "
             f"of {len(new)}", "",
             f"Old unanswerable questions without an answer: agent {silent['agent']} of "
             f"{len(unanswerable)}, /ask {silent['ask']} of {len(unanswerable)}", "",
             f"Questions where the agent was forced to use a tool: {forced} of {len(results)}", "",
             "| Agent, tool calls | Questions | Mean input tokens | Mean output tokens | Mean USD "
             "| Mean seconds | Max seconds |", "|---|---|---|---|---|---|---|"]
    finished = [r["agent"] for r in results if r["agent"]["error"] is None]
    for calls in sorted({len(a["steps"]) for a in finished}):
        group = [a for a in finished if len(a["steps"]) == calls]
        lines.append(_mean_row(str(calls), group))
    asked = [r["ask"] for r in results if r["ask"] and r["ask"]["llm_calls"]]
    if asked:
        lines.append(_mean_row("/ask", asked))
    total = sum(cost_usd(a["input_tokens"], a["output_tokens"])
                for r in results for a in (r["agent"], r["ask"]) if a)
    return "\n".join([*lines, "", f"Total cost: {total:.4f} USD"])


def _mean_row(name: str, answers: list[dict]) -> str:
    def mean(values) -> float:
        return sum(values) / len(answers)

    return (f"| {name} | {len(answers)} | {mean(a['input_tokens'] for a in answers):.0f} "
            f"| {mean(a['output_tokens'] for a in answers):.0f} "
            f"| {mean(cost_usd(a['input_tokens'], a['output_tokens']) for a in answers):.5f} "
            f"| {mean(a['seconds'] for a in answers):.1f} "
            f"| {max(a['seconds'] for a in answers):.1f} |")


def new_output(today: date) -> Path:
    """Where this run is saved, without the extension. A second run on the same day gets "-2":
    answers that were paid and read are never overwritten."""
    first = output = RESULTS_DIR / f"{today.isoformat()}-agent"
    number = 1
    while output.with_suffix(".json").exists():
        number += 1
        output = first.with_name(f"{first.name}-{number}")
    return output


def main() -> None:
    # Only these two settings: the rest of .env describes the development database.
    settings = dotenv_values(EVALUATION_DIR.parent / ".env")
    for name in ("ANTHROPIC_API_KEY", "LLM_MODEL"):
        if settings.get(name):
            os.environ.setdefault(name, settings[name])
    agent_llm, generator = load_agent_llm(), load_answer_generator()
    if agent_llm is None or generator is None:
        raise RuntimeError("ANTHROPIC_API_KEY is not set, in .env or in the terminal")

    key = json.loads((EVALUATION_DIR / "agent_questions.json").read_text(encoding="utf-8"))
    questions = load_questions(key)
    output = new_output(date.today())

    def save(results: list[dict]) -> None:
        content = {"llm": get_llm_model(), "now": key["now"], "results": results}
        output.with_suffix(".json").write_text(
            json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            newline="\n")
        output.with_suffix(".md").write_text(reading_sheet(results), encoding="utf-8",
                                             newline="\n")
        last = results[-1]
        print(f"{last['question_id']}: answered={last['agent']['answered']} "
              f"{last['agent']['problems'] or ''}", flush=True)

    embedder = load_embedding_model()
    with throwaway_database(), database.SessionLocal() as db:
        user = store_recordings(db, embedder, key["recordings"], EVALUATION_DIR / "segments")
        results = evaluate(db, embedder, agent_llm, generator, user, key, questions, save)
    print(f"\n{summary(results)}\n\nSaved {output}.json and .md")


if __name__ == "__main__":
    main()
