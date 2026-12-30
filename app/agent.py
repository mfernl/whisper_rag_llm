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
from datetime import datetime
from typing import Annotated, Literal, TypedDict
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent_llm import AgentAnswer, AgentLLM
from app.agent_prompt import AGENT_SYSTEM_PROMPT, build_question_message
from app.agent_tools import Evidence, ToolResult, search_transcript
from app.answers import ValidatedAnswer, validate_answer
from app.ask import CitationOut, StatementOut, format_time
from app.dates import calendar_for
from app.embeddings import Embedder
from app.limits import check_question_quota
from app.llm import LLM_TIMEOUT_SECS, LLMProviderError, LLMTimeout
from app.models import AskLog, User
from app.retrieval import RetrievedChunk

logger = logging.getLogger(__name__)

# Limits of one question (AC-4.1 to AC-4.3).
MAX_TOOL_CALLS = 4
RUN_TIMEOUT_SECS = 60
# LangGraph's own limit of steps, a second barrier. The longest run has 9: 5 calls to the LLM and
# 4 to the tools. More than 12 means that our own count has a bug.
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


def call_llm(state: AgentState, runtime: Runtime[AgentContext]) -> dict:
    """The "llm" node: ask the LLM for its next step. Returns only the keys that change."""
    # LLMTimeout and LLMProviderError are not caught: POST /agent turns them into 504 and 502.
    context = runtime.context
    seconds_left = context.deadline - context.clock()
    if seconds_left <= 0:
        raise LLMTimeout("the question has used all its time")
    # With no tool calls left, this is the last call: the LLM has to answer.
    step = context.llm.next_step(state["messages"],
                                 allow_tools=len(state["steps"]) < MAX_TOOL_CALLS,
                                 timeout=min(LLM_TIMEOUT_SECS, seconds_left))
    return {
        "messages": [step.message],
        "answer": step.answer,
        "usage": [LLMUsage(step.input_tokens, step.output_tokens)],
    }


# What the LLM reads when it asks for a tool that doesn't exist.
UNKNOWN_TOOL = "Unknown tool: the only one is search_transcript."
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
    # TODO 1: the calendar of the question: today and the days before it, in the user's zone.
    calendar = calendar_for(now,zone)
    # TODO 2: the two messages, in this order: our rules (a SystemMessage), and then the calendar
    #         and the question together (a HumanMessage).
    system_msg = SystemMessage(AGENT_SYSTEM_PROMPT)
    human_msg = HumanMessage(build_question_message(question,calendar=calendar))

    return AgentState(
        messages = [system_msg, human_msg],
        evidence = Evidence(),
        steps = [],
        usage = [],
        answer = None
    )


def make_run_context(username: str, is_admin: bool, *, zone: ZoneInfo, llm: AgentLLM,
                     embedder: Embedder,
                     clock: Callable[[], float] = time.monotonic) -> AgentContext:
    """The fixed part of a run. The LLM never sees any of it (AC-5.1)."""
    # TODO 4: whose recordings does this run search? Read what `username` means in AgentContext.
    user = username if not is_admin else None
    # TODO 5: the deadline: the moment when the run has used its RUN_TIMEOUT_SECS seconds. Ask
    #         `clock` what time it is.
    now = clock()
    limit = now + RUN_TIMEOUT_SECS
    # TODO 6: return the AgentContext. Its nodes must read the same clock as you did here.
    return AgentContext(
        username = user,
        zone = zone,
        deadline = limit,
        llm = llm,
        embedder = embedder,
        clock = clock
    )


class FragmentCitation(CitationOut):
    """One cited fragment: the citation of /ask, plus `kind`. T8 adds two more kinds."""
    kind: Literal["fragment"]
    # Not shown when it is None, so a normal user never sees the field.
    username: str | None = Field(default=None, exclude_if=lambda owner: owner is None)


class AgentResponse(BaseModel):
    """The answer of the agent. `steps` are the tool calls it made, in order, also when
    `answered` is false (AC-1.3)."""
    answered: bool
    statements: list[StatementOut]
    citations: list[FragmentCitation]
    steps: list[ToolStep]


def check_answer(state: AgentState) -> ValidatedAnswer:
    """What can be trusted of the LLM's answer, at the end of a run (AC-5.7)."""
    # Only fragments can be cited: a recording (s1) can't, until T8.
    return validate_answer(state["answer"], set(state["evidence"].chunks), AGENT_SYSTEM_PROMPT)


def _cite(label: str, chunk: RetrievedChunk, *, is_admin: bool) -> FragmentCitation:
    """The citation of one label. Every value comes from the database, never from the LLM's text
    (AC-6.2)."""
    return FragmentCitation(kind="fragment", id=label, source_type=chunk.source_type,
                            source_id=chunk.source_id, start_ms=chunk.start_ms,
                            end_ms=chunk.end_ms, start=format_time(chunk.start_ms),
                            text=chunk.text, username=chunk.owner if is_admin else None)


def build_response(state: AgentState, answer: ValidatedAnswer, *, is_admin: bool) -> AgentResponse:
    """The final state as the user sees it. `answer` is what check_answer() returned."""
    chunks = state["evidence"].chunks
    # Each cited label once, in order of first use (a dict keeps the insertion order).
    cited = dict.fromkeys(label for s in answer.statements for label in s.citation_ids)
    return AgentResponse(
        answered=answer.answered,
        statements=[StatementOut(text=s.text, citations=s.citation_ids)
                    for s in answer.statements],
        citations=[_cite(label, chunks[label], is_admin=is_admin) for label in cited],
        steps=state["steps"])


def _log_run(state: AgentState, started: float, *, answer: ValidatedAnswer | None = None,
             error: Exception | None = None) -> None:
    """The one log line of a run (AC-4.7), with its `answer` or with the `error` that ended it.
    Only names, ids and counts: never the question, a search text, a fragment or the answer.
    `started` comes from time.perf_counter()."""
    # The LLM writes the name of an unknown tool, so that name is a text too.
    tools = [step.tool if step.tool == "search_transcript" else "unknown"
             for step in state["steps"]]
    # llm_calls are the calls that answered: a call that failed gives no tokens.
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
    # TODO 1: prepare the two pieces of step 2: the first state and the context.
    state = first_state(question,now,zone)
    context = make_run_context(username,is_admin,zone=zone,llm=llm,embedder=embedder)
    # TODO 2: run the graph with AGENT_GRAPH.stream(..., stream_mode="values"), and not with
    #         invoke(). It gives the whole state after each node: keep the last one.
    run_graph = AGENT_GRAPH.stream(state,context=context,stream_mode="values")
    # TODO 3: if the run fails, whatever the error is: log it with _log_run() and the last state you
    #         have, and let the same error go on.
    try:
        for state in run_graph:
            last = state
    except Exception as error:
        _log_run(last, started, error=error)
        raise

    answer = validate_answer(last["answer"],set(last["evidence"].chunks),AGENT_SYSTEM_PROMPT)
    _log_run(last,started,answer = answer)
    return build_response(last,answer,is_admin=is_admin)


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
