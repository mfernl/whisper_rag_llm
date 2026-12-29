"""The agent's loop (spec 007 R4, plan section 2): the LLM decides, our code runs the tool, and
the LLM reads the result, until it answers.

    START -> llm --(tool call)--> tools --> llm ...
              +---(answer)---> END
"""
import operator
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, TypedDict
from zoneinfo import ZoneInfo

from langchain_core.messages import AnyMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime

from app.agent_llm import AgentAnswer, AgentLLM
from app.agent_tools import Evidence, ToolResult, search_transcript
from app.embeddings import Embedder
from app.llm import LLM_TIMEOUT_SECS, LLMTimeout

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
