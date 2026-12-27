# 0010 — The agent: our own LangGraph graph with fixed queries

- Status: Accepted
- Date: 2026-12-27
- Constitution: v4.6.0 → v4.7.0 (MINOR: section 1 adds LangGraph; section 5 adds recording metadata to what may be sent to the LLM provider)
- Decided in: `specs/007-agent/spec.md` section 7 (Q4, Q9, Q10) and `specs/007-agent/plan.md` section 10 (P1)

## Context
- `/ask` does one search and one LLM call. It can't answer questions that need a date, a duration or a count, such as "What did they say about the budget last Tuesday?".
- "What does my longest recording say about engines?" needs a query first, and then a search that uses its result. The LLM has to choose the next step, which is what LangGraph's docs call an agent and not a workflow ([workflows and agents](https://docs.langchain.com/oss/python/langgraph/workflows-agents)).
- With tools, an instruction hidden in a recording can do more than change the text of an answer: it can make the LLM call a tool. The limits and the owner filter can't depend on the LLM behaving well.

## Decision
1. **LangGraph's Graph API, with our own graph:** two nodes (`llm` and `tools`), and our own `tools` node instead of the ready-made `ToolNode`. The number of calls, the labels, the errors and the time limit are in our code, where they can be read and tested.
2. **Two read-only tools:** `search_transcript` and `query_metadata`. **The queries are fixed:** the LLM chooses validated arguments (dates, type, order), never SQL. The owner filter is in our SQL and the identity comes from the token.
3. **Recording metadata may be sent to Anthropic:** the dates, durations, types and states of the asker's recordings. Without them the LLM can't say which recording is the longest or how many there are. Usernames, source ids, audio and embeddings are still never sent; the LLM sees labels (`s1`) instead of ids, because a session id contains its owner's username.
4. **Version:** `langgraph` 1.3.6, pinned in `requirements.txt`. The other packages it brings are not imported by our code, so they are not pinned.

## Alternatives
- **`create_agent` from the `langchain` package:** a ready-made loop, and what the docs suggest by default; they recommend LangGraph directly for those who need control over the state and the flow ([overview](https://docs.langchain.com/oss/python/langgraph/overview)). It is the fallback if our loop doesn't work by the end of day 2.
- **`ToolNode`:** by default it runs several calls in parallel, and it doesn't give our count, labels and steps directly (plan P1).
- **SQL written by the LLM:** it could answer any question, but the owner filter would depend on the LLM writing it, which breaks constitution section 5. LangChain also warns about running SQL written by a model ([SQL agent](https://docs.langchain.com/oss/python/langchain/sql-agent)).
- **A loop of our own without LangGraph:** possible with two tools (Claude's judgment), but LangGraph already gives the state, the routing and a step limit, and it costs only about 10 MiB.

## Consequences
- **Only planned questions can be answered.** A new kind of metadata question needs a change in the code.
- **Five new packages** (`langgraph`, `langgraph-checkpoint`, `langgraph-prebuilt`, `langgraph-sdk`, `ormsgpack`); no installed one changed.
- **Memory:** importing LangGraph adds about 10 MiB to the API, measured in the Linux image on 2026-12-27. The full measurement, with a 30 MB upload, is in spec 007 (AC-7.3).
- **More data leaves the server** than with `/ask`. The description of `POST /agent` and the README must say so (constitution section 5).
- **LangGraph changes fast.** The version is pinned, and the graph uses a small part of its API.
