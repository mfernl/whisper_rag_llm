"""The agent's loop (spec 007 R4, plan section 2): the LLM decides, our code runs the tool, and
the LLM reads the result, until it answers.

    START -> llm --(tool call)--> tools --> llm ...
              +---(answer)---> END
"""
import logging
import operator
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Annotated, Literal, TypedDict
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent_llm import AgentAnswer, AgentLLM, LLMStep
from app.agent_prompt import AGENT_SYSTEM_PROMPT, build_question_message
from app.agent_tools import Evidence, ToolResult, query_metadata, search_transcript
from app.answers import ValidatedAnswer, validate_answer
from app.ask import CitationOut, StatementOut, format_time
from app.dates import calendar_for
from app.embeddings import Embedder
from app.limits import check_question_quota
from app.llm import LLM_TIMEOUT_SECS, LLMProviderError, LLMTimeout
from app.models import AskLog, User
from app.recordings import RecordingState, RecordingType

logger = logging.getLogger(__name__)

# Limits of one question (AC-4.1 to AC-4.3).
MAX_TOOL_CALLS = 4
RUN_TIMEOUT_SECS = 60
# LangGraph's own limit of steps, a second barrier. The longest run has 9: the "llm" node 5 times
# and the "tools" node 4 times. More than 12 means that our own count has a bug.
RECURSION_LIMIT = 12


@dataclass(frozen=True)
class ToolStep:
    """One tool call of the run, as the response shows it in `steps` (AC-1.3)."""
    tool: str
    arguments: dict
    results: int
    error: str | None


@dataclass(frozen=True)
class LLMUsage:
    """The tokens of one LLM call. A run has a list of them, so its length is the number of
    calls (AC-4.7)."""
    input_tokens: int
    output_tokens: int


class AgentState(TypedDict):
    """What changes during a run. A node reads it and returns only the keys it changes."""
    # Annotated adds a reducer: LangGraph joins the old list and the new one with it. The other
    # keys keep only the last value.
    messages: Annotated[list[AnyMessage], add_messages]
    evidence: Evidence
    steps: Annotated[list[ToolStep], operator.add]
    usage: Annotated[list[LLMUsage], operator.add]
    answer: AgentAnswer | None


@dataclass(frozen=True)
class AgentContext:
    """What is fixed during a run. It is never in the state or in a message, so the LLM can't
    see it or change it (AC-5.1)."""
    # No default values (except the clock): a forgotten username must be an error, because None
    # searches everybody's recordings.
    username: str | None
    zone: ZoneInfo
    deadline: float
    llm: AgentLLM
    embedder: Embedder
    clock: Callable[[], float] = time.monotonic   # the tests use a fake one, and don't wait


def _next_step(state: AgentState, context: AgentContext, *, force_tool: bool = False) -> LLMStep:
    """One call to the LLM, with the time that the run has left."""
    # LLMTimeout and LLMProviderError are not caught: POST /agent turns them into 504 and 502.
    seconds_left = context.deadline - context.clock()
    if seconds_left <= 0:
        raise LLMTimeout("the question has used all its time")
    # With no tool calls left, this is the last call: the LLM has to answer.
    return context.llm.next_step(state["messages"],
                                 allow_tools=len(state["steps"]) < MAX_TOOL_CALLS,
                                 timeout=min(LLM_TIMEOUT_SECS, seconds_left),
                                 force_tool=force_tool)


def call_llm(state: AgentState, runtime: Runtime[AgentContext]) -> dict:
    """The "llm" node: ask the LLM for its next step. Returns only the keys that change."""
    step = _next_step(state, runtime.context)
    usage = [LLMUsage(step.input_tokens, step.output_tokens)]
    # An answer before any tool call has no evidence, and it can be a wrong "I don't know". So it
    # is thrown away, and the LLM is asked once more and has to use a tool (AC-1.4). An `if` and
    # not a loop: there is never a third try.
    if step.answer is not None and not state["steps"]:
        step = _next_step(state, runtime.context, force_tool=True)
        usage.append(LLMUsage(step.input_tokens, step.output_tokens))
    return {
        "messages": [step.message],
        "answer": step.answer,
        "usage": usage,
    }


# The agent's tools: exactly two, and both only read (AC-5.3).
TOOLS = ("search_transcript", "query_metadata")
# What the LLM reads when it asks for a tool that doesn't exist.
UNKNOWN_TOOL = f"Unknown tool: the only ones are {' and '.join(TOOLS)}."
# And when one reply asks for more calls than the run has left.
TOO_MANY_CALLS = "Not run: no tool calls are left. Answer with what you have."


def run_tools(state: AgentState, runtime: Runtime[AgentContext]) -> dict:
    """The "tools" node: run what the LLM asked for in its last message. Returns only the keys
    that change."""
    # Our own errors (such as the database) are not caught: they are a 500, and the LLM never
    # reads them (AC-4.4).
    tool_msgs = []
    tool_steps = []
    evidence = state["evidence"]
    for tool in state["messages"][-1].tool_calls:
        # state["steps"] has the calls of earlier turns, and tool_steps the ones of this reply.
        if len(state["steps"]) + len(tool_steps) >= MAX_TOOL_CALLS:
            response = ToolResult(content=TOO_MANY_CALLS, evidence=evidence, error=TOO_MANY_CALLS)
        elif tool["name"] == "search_transcript":
            response = search_transcript(tool["args"], evidence,
                                         embedder=runtime.context.embedder,
                                         username=runtime.context.username,
                                         zone=runtime.context.zone)
        elif tool["name"] == "query_metadata":
            response = query_metadata(tool["args"], evidence,
                                      username=runtime.context.username,
                                      zone=runtime.context.zone)
        else:
            response = ToolResult(content=UNKNOWN_TOOL, evidence=evidence, error=UNKNOWN_TOOL)

        evidence = response.evidence   # the next call must know these labels
        # The text goes to the LLM; the step, to the user.
        tool_msgs.append(ToolMessage(content=response.content, tool_call_id=tool["id"],
                                     status="success" if response.error is None else "error"))
        tool_steps.append(ToolStep(tool["name"], response.arguments, response.results,
                                   response.error))

    return {
        "messages": tool_msgs,
        "evidence": evidence,
        "steps": tool_steps,
    }


def route_after_llm(state: AgentState) -> str:
    """Where the run goes after the "llm" node: "tools" if the LLM asked for a tool, or END if it
    answered."""
    if state["answer"] is not None:
        return END
    return "tools"


def build_graph():
    """The agent: the two nodes and the arrows of the drawing at the top of this file."""
    graph = StateGraph(AgentState, context_schema=AgentContext)
    graph.add_node("llm", call_llm)
    graph.add_node("tools", run_tools)
    graph.add_edge(START, "llm")
    graph.add_conditional_edges("llm", route_after_llm)
    graph.add_edge("tools", "llm")
    return graph.compile().with_config(recursion_limit=RECURSION_LIMIT)


# Compiled once. Every question uses the same one: it holds no data of any user, because the state
# and the context come with each invoke().
AGENT_GRAPH = build_graph()


def first_state(question: str, now: datetime, zone: ZoneInfo) -> AgentState:
    """The state at the start of a run: what the LLM reads first, and nothing found yet. `now`
    is a parameter so the tests can fix the day."""
    calendar = calendar_for(now, zone)
    return AgentState(
        messages=[SystemMessage(AGENT_SYSTEM_PROMPT),
                  HumanMessage(build_question_message(question, calendar))],
        evidence=Evidence(),
        steps=[],
        usage=[],
        answer=None)


def make_run_context(username: str, is_admin: bool, *, zone: ZoneInfo, llm: AgentLLM,
                     embedder: Embedder,
                     clock: Callable[[], float] = time.monotonic) -> AgentContext:
    """The fixed part of a run. The LLM never sees any of it (AC-5.1)."""
    return AgentContext(
        username=None if is_admin else username,   # None searches everybody's recordings
        zone=zone,
        deadline=clock() + RUN_TIMEOUT_SECS,
        llm=llm,
        embedder=embedder,
        clock=clock)   # the nodes compare the deadline with this same clock


# The three kinds of citation (AC-6.1). `kind` says which one it is, so a client knows the fields
# to expect. The owner of a fragment or a recording is only for admins: exclude_if hides the field
# when it is None, so a normal user never sees it.

class FragmentCitation(CitationOut):
    """What was said (c1): the citation of /ask, plus `kind`."""
    kind: Literal["fragment"]
    username: str | None = Field(default=None, exclude_if=lambda owner: owner is None)


class RecordingCitation(BaseModel):
    """One recording (s1): its date, its duration and whether it can be searched."""
    kind: Literal["recording"]
    id: str
    source_type: RecordingType
    source_id: str
    created_at: datetime
    duration_ms: int
    state: RecordingState
    username: str | None = Field(default=None, exclude_if=lambda owner: owner is None)


class QueryCitation(BaseModel):
    """One question to the database (q1): its filters, null if not used, and its totals. It is
    what "you uploaded nothing last Tuesday" cites, because there is no recording to cite."""
    kind: Literal["query"]
    id: str
    date_from: date | None
    date_to: date | None
    type: RecordingType | None
    total_recordings: int
    total_duration_ms: int


Citation = Annotated[FragmentCitation | RecordingCitation | QueryCitation,
                     Field(discriminator="kind")]


class AgentResponse(BaseModel):
    """The answer of the agent. `steps` are the tool calls it made, in order, also when
    `answered` is false (AC-1.3)."""
    answered: bool
    statements: list[StatementOut]
    citations: list[Citation]
    steps: list[ToolStep]


def check_answer(state: AgentState) -> ValidatedAnswer:
    """What can be trusted of the LLM's answer, at the end of a run (AC-5.7)."""
    return validate_answer(state["answer"], state["evidence"].labels(), AGENT_SYSTEM_PROMPT)


def _cite(label: str, evidence: Evidence, *, is_admin: bool) -> Citation:
    """The citation of one label. Every value comes from the database, never from the LLM's text
    (AC-6.2)."""
    if label in evidence.chunks:
        chunk = evidence.chunks[label]
        return FragmentCitation(kind="fragment", id=label, source_type=chunk.source_type,
                                source_id=chunk.source_id, start_ms=chunk.start_ms,
                                end_ms=chunk.end_ms, start=format_time(chunk.start_ms),
                                text=chunk.text, username=chunk.owner if is_admin else None)
    if label in evidence.sources:
        recording = evidence.sources[label]
        return RecordingCitation(kind="recording", id=label, source_type=recording.type,
                                 source_id=recording.id,
                                 # In UTC, as GET /transcriptions gives it.
                                 created_at=recording.date.astimezone(timezone.utc),
                                 duration_ms=recording.duration_ms, state=recording.state,
                                 username=recording.owner if is_admin else None)
    query = evidence.queries[label]
    return QueryCitation(kind="query", id=label, date_from=query.date_from, date_to=query.date_to,
                         type=query.type, total_recordings=query.total_recordings,
                         total_duration_ms=query.total_duration_ms)


def build_response(state: AgentState, answer: ValidatedAnswer, *, is_admin: bool) -> AgentResponse:
    """The final state as the user sees it. `answer` is what check_answer() returned."""
    # Each cited label once, in order of first use (a dict keeps the insertion order).
    cited = dict.fromkeys(label for s in answer.statements for label in s.citation_ids)
    return AgentResponse(
        answered=answer.answered,
        statements=[StatementOut(text=s.text, citations=s.citation_ids)
                    for s in answer.statements],
        citations=[_cite(label, state["evidence"], is_admin=is_admin) for label in cited],
        steps=state["steps"])


def _log_run(state: AgentState, started: float, *, answer: ValidatedAnswer | None = None,
             error: Exception | None = None) -> None:
    """The one log line of a run (AC-4.7), with its `answer` or with the `error` that ended it.
    Only names, ids and counts: never the question, a search text, a fragment or the answer.
    `started` comes from time.perf_counter()."""
    # The LLM writes the name of an unknown tool, so that name is a text too.
    tools = [step.tool if step.tool in TOOLS else "unknown" for step in state["steps"]]
    # llm_calls are the calls that answered: a call that failed gives no tokens. If the second try
    # of call_llm() fails, the reply that it threw away is not counted either.
    line = (f"tools={tools} llm_calls={len(state['usage'])} "
            f"input_tokens={sum(u.input_tokens for u in state['usage'])} "
            f"output_tokens={sum(u.output_tokens for u in state['usage'])} "
            f"chunks={[chunk.chunk_id for chunk in state['evidence'].chunks.values()]} "
            f"latency_ms={(time.perf_counter() - started) * 1000:.0f}")
    if error is not None:
        # The texts of these two are ours (app/agent_llm.py). Any other can quote our data.
        known = isinstance(error, (LLMTimeout, LLMProviderError))
        logger.warning("agent failed %s error=%s", line, error if known else type(error).__name__)
    else:
        # A warning if the answer had a piece of our prompt (AC-5.7).
        logger.log(logging.WARNING if answer.filtered else logging.INFO,
                   "agent %s removed_citations=%d removed_statements=%d filtered=%d", line,
                   answer.removed_citations, answer.removed_statements, answer.filtered)


def run_question(question: str, *, username: str, is_admin: bool, zone: ZoneInfo, now: datetime,
                 llm: AgentLLM, embedder: Embedder) -> AgentResponse:
    """One whole run: from the question to the response, with its log line. An error goes out as
    it came, after it is logged: ask_agent() turns it into a status code."""
    started = time.perf_counter()
    state = first_state(question, now, zone)
    context = make_run_context(username, is_admin, zone=zone, llm=llm, embedder=embedder)
    # stream() and not invoke(): it gives the whole state after each node, so if the run fails, the
    # log still has what it did before.
    try:
        for state in AGENT_GRAPH.stream(state, context=context, stream_mode="values"):
            pass   # only the last state matters
    except Exception as error:
        _log_run(state, started, error=error)
        raise

    answer = check_answer(state)
    _log_run(state, started, answer=answer)
    return build_response(state, answer, is_admin=is_admin)


def ask_agent(db: Session, embedder: Embedder, llm: AgentLLM | None, user: User, question: str,
              zone: ZoneInfo, now: datetime) -> AgentResponse:
    """The steps of POST /agent around a run, in the order of ask_question() (app/ask.py). `now`
    is a parameter so the tests can fix the day."""
    # Read before the commit: afterwards SQLAlchemy would load the user again, and that would hold
    # a connection during the whole run.
    username, is_admin = user.username, user.is_admin

    # No LLM key configured (AC-1.5).
    if llm is None:
        raise HTTPException(status_code=503, detail="/agent is not available: no LLM is configured")

    # The daily limit, shared with /ask because both use the same table (AC-4.5). The question is
    # recorded now, so it counts whatever happens next.
    check_question_quota(db, username, now)
    db.add(AskLog(username=username, asked_at=now))
    db.commit()   # it also gives the connection back before the run (AC-4.6)

    # Any other error is ours: it is not caught, and FastAPI answers 500 (AC-4.4).
    try:
        return run_question(question, username=username, is_admin=is_admin, zone=zone, now=now,
                            llm=llm, embedder=embedder)
    except LLMTimeout as error:
        raise HTTPException(status_code=504, detail="The agent took too long to answer") from error
    except LLMProviderError as error:
        raise HTTPException(status_code=502, detail="The LLM provider failed") from error
