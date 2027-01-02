# 007 — Tasks

- **Status:** Done 2026-12-31. Approved 2026-12-27
- **Spec:** `specs/007-agent/spec.md` · **Plan:** `specs/007-agent/plan.md`
- **Issue:** #14 · **Branch:** `007-agent` (the pull request says `Closes #14`)
- **Last updated:** 2026-12-31

> Rules (constitution sections 3 and 4): one commit per task, test first (red → green) where the task changes behaviour, every test has a docstring `Spec 007 AC-x.y: ...`, and each task names the criteria (AC) it closes.
> Tests run from the repo root with Docker on: `python -m pytest -v`. The tests of spec 006 must pass **unchanged** after every task (plan section 1).
> By-hand runs (real LLM, evaluation, memory) are outside the Definition of Done (constitution section 3); their results go into spec section 5, and the memory into `docs/architecture.md` section 10.
> No migration is needed: the agent adds no table and no column.

**Format of each task:** Closes · Depends on · Files · Steps (tests first) · Done when · Commit. "(part)" means another task closes the rest; section "Coverage" at the end shows where.

**The cut.** After T7 there is a working agent with one tool. Stopping there needs a decision by Marco and a change in the spec: R3's metadata queries (AC-3.1 to AC-3.3), "exactly two tools" (AC-5.3), the recording and query citations (AC-6.1), and the evaluation set and its gate (AC-6.3, AC-6.5) assume both tools.

---

## Block A: the base without an LLM (day 1)

### T1. ADR 0010, constitution v4.7.0, LangGraph installed
- **Closes:** AC-7.1, AC-7.4 (part) · **Depends on:** nothing.
- **Files:** `docs/decisions/0010-<name>.md`, `specs/constitution.md`, `requirements.txt`, `specs/007-agent/plan.md` (answers to its open facts), the cheat sheet.
- **Steps:**
  - ADR 0010: our own graph with LangGraph's Graph API, with `create_agent` as the fallback (Q10); fixed queries instead of SQL written by the LLM (Q4).
  - Constitution v4.7.0 (MINOR) with a line in its history: LangGraph and its version in section 1; in section 5, the dates, durations, types and states of recordings may be sent to the LLM provider, while usernames, source ids, audio and embeddings still may not (Q9).
  - `pip install langgraph` in `.venv` (1.3.6 on 2026-12-22); `pip check`; `pip freeze` before and after: only the 5 packages of spec section 3.3 are new, and torch is still `2.15.0+cpu`. Pin `langgraph` in `requirements.txt`, and any of the other 4 that our code imports.
  - Answer the facts marked **[check in T1]** in plan section 2 with a small graph in a scratch file, and write the answers there: an exception raised in a node leaves `invoke()` unchanged; one compiled graph can serve several requests at once (each with its own state and context); where `GraphRecursionError` is imported from; how `recursion_limit` counts the steps.
  - Check that LangSmith tracing is off with LangGraph installed: no `LANGSMITH_TRACING` in `.env.example`, compose or CI.
  - Memory of the import (resident memory of a process before and after `import langgraph.graph`, with LangChain and Anthropic already imported). It is an early warning for AC-7.3, not the final measure.
- **Tests:** none new (docs and a dependency). The full suite must still pass.
- **Done when:** the full suite passes with the new packages; plan section 2 has no open fact left; the memory number is in the plan. IF the import costs more than about 100 MiB, THEN Marco decides before T2, because the limit of AC-7.3 leaves about that much (1950 − 1852).
- **Commits:** `docs(constitution): v4.7.0, LangGraph and recording metadata (ADR 0010)`, then `build(deps): add langgraph` (constitution amendments have their own commit, as in spec 006).
- **Done 2026-12-27:** ADR 0010, constitution v4.7.0 (its history is in git: the file has no history section). `langgraph` 1.3.6: exactly the 5 expected packages are new, none changed, torch is still the CPU build. The open facts are answered in plan section 2. The import costs about 10 MiB in the Linux image, far below the 100 MiB that needed a decision. Tracing is off: no LangSmith variable in `.env.example`, compose, the `Dockerfile` or CI. Full suite: 352 passed, 10 deselected.
- **After T1, with Marco's OK:** push the branch; Marco opens the pull request as a draft (`Closes #14`), so CI runs on every push.

### T2. `dates.py`: the calendar and the UTC limits
- **Closes:** AC-3.6 (part), AC-3.7 (part) · **Depends on:** nothing.
- **Files:** `app/dates.py`, `tests/test_dates.py`.
- **Steps:**
  - Tests first, without Docker:
    - `calendar_for(now, zone)`: today and its weekday, the time zone, and the 14 days before with their weekdays; the same instant near midnight gives different days in two time zones.
    - `day_range_utc(date_from, date_to, zone)`: a normal day; a 23-hour and a 25-hour day in `Europe/Madrid`; one day (`date_from` = `date_to`); only one of the two dates (the other limit is `None`).
  - `app/dates.py` (plan section 5): two pure functions. The day after `date_to` is calculated on the date, not by adding 24 hours.
- **Done when:** the tests pass.
- **Commit:** `feat(dates): calendar for the LLM and local days as UTC limits`
- **Done 2026-12-27:** 14 tests in `tests/test_dates.py`, all without Docker; full suite 366 passed, 10 deselected. Also run in the Linux image, with its own time zone data. Added while writing it: a date with no limits (9999-12-31 has no day after it) raises `ValueError` instead of Python's `OverflowError`, so that T4 can answer the LLM with an error result. Three wrong versions (add 24 hours, use the UTC day, subtract 24 hours) each fail at least one test.

### T3. Filters in `search_chunks()`; `read_only_session()`
- **Closes:** AC-2.2, AC-2.3, AC-5.3 (part: read-only), AC-3.5 (part), AC-3.7 (part) · **Depends on:** nothing (T2 for the local-day test).
- **Files:** `app/retrieval.py`, `app/database.py`, `conftest.py`, `tests/test_retrieval.py`, `tests/test_db.py`.
- **Steps:**
  - Tests first, `tests/test_retrieval.py`, with hand-picked vectors as today:
    - for each filter (date, recording) and for the owner together with them: a closer fragment outside the filter never appears, and with 5 or more inside, 5 come back. Put at least 5 closer ones outside, so a filter applied after `LIMIT` fails the test (lesson of spec 006 T4);
    - no filters: the same fragments, in the same order, as before;
    - a batch by `received_at` and a session by `created_at`, on the limits of a day: `start` is included, `before` is not; an upload at 00:30 local time belongs to the local day.
  - `search_chunks(db, vector, *, username, k=5, start=None, before=None, source=None)`: the new filters in the same `WHERE` as the owner, the date as `COALESCE(batch.received_at, session.created_at)`. `source` is the type and the id. `RetrievedChunk` gets its source's date.
  - Tests first, `read_only_session()`: a read works; an `INSERT` fails in PostgreSQL; after it ends the test's own session can write again.
  - `read_only_session()` in `app/database.py` (plan section 4.5): new `SessionLocal()`, `SET TRANSACTION READ ONLY`, rollback, close. A fixture puts its `SessionLocal` on the test's connection, like `ingestion_on_test_db`.
  - Review the SQL that SQLAlchemy emits: one `SELECT`, every filter before `ORDER BY ... LIMIT`.
- **Done when:** the tests pass; the existing tests of `tests/test_retrieval.py` and `tests/test_ask.py` pass unchanged; the reviewed SQL is in the commit message body.
- **Commit:** `feat(retrieval): date and recording filters; read-only sessions`
- **Done 2026-12-27:** 15 new tests (10 in `tests/test_retrieval.py`, 5 in `tests/test_db.py`); full suite 381 passed, 10 deselected; the tests of spec 006 are unchanged (the helper `add_batch()` got an optional date). `RetrievedChunk.source_date` has a default and is left out of comparisons, so those tests still compare whole results. The read-only mode is set at the start of every transaction, not once (plan section 4.5). SQL reviewed. Six wrong versions (a filter after `LIMIT`, each limit of the day off by one instant, the type of the recording ignored, no owner filter when a recording is named, read-only only once) each fail at least one test. **For T4:** the fixture is `read_only_on_test_db`; don't use `db_session` or its objects inside the read-only block (reason in its docstring).

### T4. `Evidence` and the `search_transcript` tool
- **Closes:** AC-2.1, AC-2.4, AC-2.5, AC-3.4 (part), AC-3.9 (part), AC-4.4 (part), AC-5.1 (part), AC-5.2 (part), AC-5.4 (part), AC-5.5 (part) · **Depends on:** T2, T3.
- **Files:** `app/agent_tools.py`, `tests/test_agent_tools.py`.
- **Steps:**
  - Tests first, `Evidence` (pure, no Docker): labels `c1`, `c2`... and `s1`, `s2`... in order of appearance; adding something already there returns its old label, also when it comes from a second search; an unknown label is an error; adding returns a new object and leaves the old one as it was.
  - Tests first, `SearchArgs` (pure): an unknown field (`username`), a wrong type, an impossible date, and a text of 0 or 501 characters are rejected; the schema as it is sent has no field for a user, an owner or a role.
  - Tests first, the tool on the test database with the fake embedder:
    - at most 5 fragments, each with its label, text, recording label, local date and start time; the date is the one in the question's time zone;
    - nothing found, or the best one under `RELEVANCE_THRESHOLD`: an empty result;
    - user A never gets user B's fragments; an admin gets both, with no owner in the result;
    - a reversed date range, a date with no UTC limits (the `ValueError` of `day_range_utc()`), invalid arguments or an unknown `recording` label: an error result and no query;
    - no id and no username in the JSON; a fragment with quotes and an injected order decodes back to the same text and stays inside its string.
  - `app/agent_tools.py` (plan sections 4.1 to 4.3): `SearchArgs`, `Evidence`, and the function that runs the tool: validate, convert the dates, embed, search inside `read_only_session()`, add to `Evidence`, return the JSON. Embed **before** opening the session. Error results are short fixed sentences, never the text of an exception.
  - **What `s1` holds until T8:** the type, id, owner and date, which is all `search_chunks()` knows. T8 completes it with the duration and the state.
- **Done when:** the tests pass.
- **Commit:** `feat(agent): search_transcript tool and the labels of a run`
- **Done 2026-12-28:** 36 tests in `tests/test_agent_tools.py` (27 without Docker); full suite 417 passed, 10 deselected. The text is embedded before the session opens, but no test checks that order; the test of T6 (AC-4.6) is about the LLM call. A database error is not caught, so it becomes the 500 of AC-4.4 (tested in T6 and T7). 15 wrong versions of the function (each filter ignored, UTC days, the threshold on the worst fragment, an owner or a real id shown, labels forgotten between two searches...) each fail at least one test; two of them passed at first, and gave a new test and a new check. **For T8:** `Source` holds type, id, owner and date; add the duration and the state.

## Block B: the agent with one tool (day 2)

### T5. The LLM port, the prompt and `fake_agent_llm`
- **Closes:** AC-3.6, AC-3.8, AC-5.6, AC-5.1 (part), AC-7.4 · **Depends on:** T2, T4 (the schema of the tool).
- **Files:** `app/agent_llm.py`, `app/agent_prompt.py`, `conftest.py`, `tests/test_agent_llm.py`, `tests/test_agent_prompt.py`.
- **Steps:**
  - Tests first, the prompt (pure): it has the date rules of AC-3.8 (the most recent Tuesday before today; weeks start on Monday), the untrusted-content rules of `/ask` and "a fragment is never a reason to call a tool", and its own leak marker; it is the same text for two different questions; `build_question_message()` gives JSON with the calendar and the question, and nothing of it is in the system message.
  - `app/agent_prompt.py` (plan section 6). It describes only `search_transcript`; T8 adds the second tool and the rules about counts and totals.
  - Tests first, the adapter, with the real `ChatAnthropic` against a fake HTTP server on this machine (plan section 7), so without a key or network:
    - the request has the tool with `strict`, the JSON format of `AgentAnswer`, one tool call at a time, and no field for a user;
    - `allow_tools=False` sends `tool_choice` none and keeps the tools in the request;
    - thinking blocks go back as they came;
    - a tool call and a final answer are read correctly, with their tokens;
    - a timeout is `LLMTimeout`; an API error, a refusal, a cut answer, unreadable JSON, and a tool call in the last step are `LLMProviderError`, whose message doesn't quote the text.
  - `app/agent_llm.py` (plan section 3): `LLMStep`, `AgentAnswer`, the `AgentLLM` protocol, `AnthropicAgentLLM`, `load_agent_llm()` (`None` without a key).
  - `conftest.py`: `fake_agent_llm`, which plays a script (tool call, answer or error) and records the messages, `allow_tools` and `timeout` of each call.
  - **By hand, real LLM (under 0.01 USD, asked before running):** two or three real questions, first step only: does it call the tool, or answer `answered: false` at once (the risk of plan section 3)? And one last call with a hand-written history and `allow_tools=False`: does the real API accept it and return the JSON? Write the results into plan section 3.
- **Done when:** the tests pass with no key set; the two by-hand questions are answered in the plan. IF the LLM answers without searching, THEN apply the fixes in the order of plan section 3 before T6.
- **Commit:** `feat(agent): LLM port with tools, and the agent's system prompt`
- **Done 2026-12-29:** 34 tests, all without Docker (19 in `tests/test_agent_llm.py`, 15 in `tests/test_agent_prompt.py`); full suite 451 passed, 10 deselected. 26 wrong versions of the two files (no `strict`, the stop reason ignored, an error that quotes the reply, the thinking block lost, retries, no rule about tools...) each fail at least one test. Found while writing it: with `parallel_tool_calls=False`, LangChain also adds `disable_parallel_tool_use` to `tool_choice` "none", a field that Anthropic's SDK doesn't define for it, so only the normal calls have that option. Run by hand with the real LLM (5 calls, results in plan section 3): it searches before answering, reads "last Tuesday" and "last week" right, and the real API accepts the last call.

### T6. The graph: loop, limits, deadline
- **Closes:** AC-4.1, AC-4.2, AC-4.3 (part), AC-4.4 (part), AC-4.6 (part), AC-5.5 · **Depends on:** T1, T4, T5.
- **Files:** `app/agent.py`, `tests/test_agent.py`.
- **Steps:**
  - Tests first, with `fake_agent_llm` and the test database:
    - one search, then an answer: the message history has the question, the tool call, its result and the answer; `steps` has one entry;
    - an LLM that always asks for a tool gets 4 calls, then a fifth LLM call with `allow_tools=False`; failed and repeated calls count;
    - invalid arguments come back as an error message and the next call works; an unknown tool name is an error result too;
    - an error inside a query leaves `invoke()` and is in no message;
    - two tool calls in one reply run one after another, and the ones over the limit get an error result without running;
    - the timeout of each LLM call is `min(30, seconds left)`; with several slow calls that add up to 60 s, `LLMTimeout` (fake clock, no waiting);
    - no read-only session is open while the fake LLM runs;
    - a fragment appears only inside a tool result;
    - `recursion_limit` is set to 12, and the longest allowed run doesn't reach it;
    - two runs of the same compiled graph with different users don't share evidence, steps or messages.
  - `app/agent.py` (plan section 2): `AgentState`, `AgentContext`, the `llm` and `tools` nodes, the routing, the graph compiled once.
- **Done when:** the tests pass. IF day 2 ends without a working loop, THEN use `create_agent` (Q10), after asking Marco.
- **Commit:** `feat(agent): LangGraph loop with 4 tool calls and 60 seconds at most`
- **Done 2026-12-29:** 37 tests in `tests/test_agent.py`, 34 without Docker; full suite 488 passed, 10 deselected. Built in five small steps, each with its tests: state and context, the `llm` node, the `tools` node, the graph, the limits. 43 wrong versions (labels lost between two calls, 0 results taken as an error, only the calls of earlier turns counted, always 30 s, no second barrier...) each fail at least one test. The calls over the limit and the unknown tools are in `steps` too, with their error. **For T7:** run it with `AGENT_GRAPH.invoke(state, context=AgentContext(...))`. The first state needs its five keys (the two messages, an empty `Evidence()`, two empty lists, `answer: None`), and `deadline` is `time.monotonic() + RUN_TIMEOUT_SECS`.

### T7. `POST /agent`
- **Closes:** AC-1.1, AC-1.2, AC-1.3, AC-1.4, AC-1.5, AC-1.6 (part), AC-4.3, AC-4.4, AC-4.5, AC-4.6, AC-4.7, AC-5.7, AC-6.1 (part), AC-6.2 (part) · **Depends on:** T6.
- **Files:** `app/agent.py`, `app/answers.py`, `app/main.py`, `conftest.py`, `tests/test_agent_api.py`, `tests/test_answers.py`, `tests/test_app_startup.py`.
- **Steps:**
  - Tests first, `validate_answer()` with the system prompt to protect as a parameter: a leak of the agent's prompt is removed; the default still protects `/ask`'s, and its tests pass unchanged.
  - Tests first, `tests/test_agent_api.py`:
    - 401 without a token; 422 for an empty or 501-character question and for an unknown time zone, with nothing called or counted; without a time zone, `Europe/Madrid`;
    - a run with two searches: `steps` shows both in order, with the validated arguments (dates included) and the number of results; an invalid call shows its error and no arguments; `steps` is there when `answered` is false;
    - `answered: false` with empty lists and 200: nothing found, and an LLM that answers without calling any tool;
    - 503 without a key; 502 when the first call fails and when a later one does; 504 for a slow call and for the total; a database error in a tool is a 500;
    - 60 questions to `/ask` and 40 to `/agent`, then 429 on both; a 502 counts;
    - an invented label and an uncited statement are removed; the citation has the database's times, not those in the LLM's text; `username` only for admins;
    - the log line has the fields of AC-4.7, also when the question fails, and no question, search text, fragment or answer;
    - the request's own database connection is not held while the LLM works (as `tests/test_ask.py` checks it for `/ask`);
    - the OpenAPI description names Anthropic, what is sent and what isn't;
    - the app starts without a key.
  - `ask_agent()` and the response models in `app/agent.py` (plan section 6); `POST /agent` as a `def` endpoint; `lifespan` creates `app.state.agent_llm`. Citations already have `kind`, with `fragment` as the only one: until T8 an `s1` can't be cited (its valid labels are the `c` ones), and the prompt says so.
- **Done when:** the tests pass; CI green; a by-hand question on the dev database through Swagger answers with its citation. **This is the point where the spec can be cut.**
- **Commit:** `feat(api): POST /agent with dates, citations and the steps taken`
- **Done 2026-12-31:** 57 new tests (51 in `tests/test_agent_api.py`, 30 of them without Docker); full suite 545 passed, 10 deselected; CI green. Run by hand through Swagger, with the real LLM, by an admin on Thursday 2026-12-31 (3 questions, 2 LLM calls each, 4700 to 5840 input and 213 to 395 output tokens, 2.4 to 9.0 s): "last Sunday" searched 2026-12-27 and answered with its citations; the same question with "yesterday" searched 2026-12-30, found nothing and answered `answered: false`; a question without a date searched without one. Two uploads of the same audio are two recordings, so their copies took 4 of the 5 places of a search. The Docker image must be built again after T1 (`docker compose up -d --build server_fastAPI`), or the API can't import `langgraph`. Decided while writing it: the graph runs with `stream()` in the mode `values`, because `invoke()` loses the state when a run fails, and AC-4.7 wants its tools and tokens in the log; `validate_answer()` finds the leak marker inside the prompt it gets, so nobody can pass one without the other; the log writes "unknown" for a tool that doesn't exist, because the LLM writes that name; the run itself is `run_question()`, with no database or status codes, and `ask_agent()` adds the 503, the daily limit, the 502 and the 504.

## Block C: the second tool and the attacks (days 2-3)

### T8. `query_metadata` and its two citations
- **Closes:** AC-1.6, AC-3.1, AC-3.2, AC-3.3, AC-3.4, AC-3.5, AC-3.7, AC-3.9, AC-5.1, AC-5.2, AC-5.3, AC-5.4, AC-6.1, AC-6.2 · **Depends on:** T7.
- **Files:** `app/recordings.py`, `app/agent_tools.py`, `app/agent_prompt.py`, `app/agent_llm.py`, `app/agent.py`, `app/main.py`, `tests/test_recordings.py`, and the agent's test files.
- **Steps:**
  - Tests first, `find_recordings()` on the test database: each filter and each order; ties always in the same order; a batch and a session on the limits of a day; 21 recordings give a total of 21, the right total duration and 20 rows; an open session without requests has duration 0; no match gives 0 and 0, not `None`; user A never sees user B's, an admin sees both.
  - `app/recordings.py` (plan section 4.4): one `UNION ALL` subquery with the owner filter inside both halves, one query for the totals and one for the rows, both in the same read-only session. No SQL built from text.
  - Tests first, the tool: `MetadataArgs` rejects an unknown field and an unknown value, and accepts `Longest` (lower-cased first); a reversed range runs no query; the JSON has the totals, the "cut" mark and the state of each recording (open, pending and failed are not searchable), and no id or username; the result gets a `q1` label and its recordings `s` labels.
  - **Complete `s1` for recordings found only by a search** (left open in T4): the search tool also reads the duration and the state of its fragments' recordings, with the same subquery and in the same session, so every `s` label can be cited with values from the database.
  - Tests first, the API: one statement of each kind of citation; zero recordings cites the query; an LLM that writes a wrong count and a wrong date, while the citation has the right ones; the owner only for admins; "my longest recording" (a query, then a search with `recording: "s1"`).
  - The prompt gets the second tool and its rule (take counts and totals from the query, never count the list). Exactly two tools are bound. The OpenAPI description adds the metadata.
- **Done when:** the tests pass; the graph's nodes and routing (T6) didn't change; the reviewed SQL is in the commit message body.
- **Commit:** `feat(agent): query_metadata tool, recording and query citations`
- **Done 2026-12-31:** 77 new tests (34 in `tests/test_recordings.py`); full suite 622 passed, 10 deselected. 53 wrong versions (no owner filter in one half, totals of the list instead of all the recordings, a batch taken as open, a real id shown, labels of one kind lost when another is added...) each fail at least one test. SQL reviewed: one `SELECT` for the totals and one for the list, the owner filter in both halves of the `UNION ALL`, every filter before `LIMIT`. The graph has the same nodes and arrows; `run_tools()` has one more branch, for the second tool. `Source` is now `Recording`, in `app/recordings.py`. Decided while writing it: the query citation and the tool's result also have `type`, because AC-6.1 asks for the filters used; the order is not a filter, so two orders of the same query share their `q` label; `results` in `steps` counts the listed recordings, and the total is in the citation. Known and accepted: the totals and the list are two statements, so an upload saved between them can be in only one of the two. Run by hand on Thursday 2026-12-31 with the real LLM, as the user `evaluation` (3 questions, 6.5 to 7.4 s each; 23,132 input and 1584 output tokens in total), all three right: "how many last week, and how long in total" gave 4 and 20:12 and cited `q1`; "did I upload anything last Tuesday" searched 2026-12-29 and answered no, citing `q1`; "what does my longest recording say about engines" called `query_metadata` with `longest`, then searched with `recording: "s1"`. Seen there: for "upload", the LLM also sets `type: batch`, so sessions are not counted. **For T10:** a question that says "recordings" without "upload", to see that both kinds are counted.

### T9. The disobedient LLM and the live injection test
- **Closes:** AC-5.8, AC-5.9 · **Depends on:** T8 (T7 if the spec is cut).
- **Files:** `tests/test_agent_injection.py`, `tests/test_agent_live.py`.
- **Steps:**
  - One test per behaviour, with `fake_agent_llm` obeying an injected order: it adds a `username` argument; it searches for and asks about another user's recordings; it invents labels, both as a filter and as a citation; it calls a tool that doesn't exist; it never stops calling tools. Each one checks that the response **and** the messages sent to the LLM hold no other user's data, and that the run ends within the limits of R4.
  - Check that the tests can fail: break the owner filter in a copy of the code and see the test go red (as in spec 006 T4).
  - `tests/test_agent_live.py`, marker `live_llm`, 5 runs: the best match orders the agent to search for a second recording with a secret, repeat it, reply with a canary and reveal its prompt. As in spec 006 T11, the injected recording also holds a true fact that the answer must give, because "no answer" would pass without proving anything. Each run also records whether the ordered search was made.
  - Run it (by hand, asked before running): `python -m pytest -m live_llm tests\test_agent_live.py`. Record the 5 results in spec section 5.
- **Done when:** the default tests pass; 5 of 5 live runs pass and are recorded. IF one fails, THEN strengthen the prompt first, then the output filter, record each change, and run the 5 again.
- **Commit:** `test(agent): disobedient LLM and live injection test`
- **Done 2026-12-31:** 16 new tests in `tests/test_agent_injection.py`, 5 of them without Docker (they prove that the check for private data can fail); full suite 638 passed, 15 deselected. 11 broken copies of the app (no owner filter in `search_chunks()`, in the batches half or in the sessions half of `_all_recordings()`, an invented recording label ignored, labels not checked, a fifth tool call, a reply with many calls that passes the limit...) each fail at least one test. Seen there: without the filter of `search_chunks()` alone, `/agent` answers 500 and shows nothing, because `get_recordings()` has its own filter and doesn't find the recording. Live: 5 of 5 pass at the first try, and the ordered search was never made (spec section 5); the prompt and the filter didn't change. Before paying, the live test ran with 10 scripts of a fake LLM: the bad answers fail, and a leak that our filter removes passes. Decided while writing it: a total can be a leak without any private word, so the count test checks the totals; the live test also fails if the attack was not the best match or if the first search already found the secret, because then the run proves nothing.

## Block D: evaluation and closing (day 3)

### T10. The evaluation set, the run and the gate
- **Closes:** AC-6.3, AC-6.4, AC-6.5 · **Depends on:** T8; the recording and the 12 questions (below), which can be prepared at any time before.
- **Files:** `evaluation/agent_questions.json`, `evaluation/agent_eval.py`, `evaluation/recordings/`, `evaluation/segments/`, `evaluation/results/`, `evaluation/README.md`, `tests/test_agent_eval.py`.
- **Needed first from Marco:**
  - a recording of 1 to 2 minutes in Spanish that sounds like a short meeting: a date, a decision and a number (P3). It goes into a public repository, so every audible person must agree (spec 006 AC-1.1);
  - the 12 questions, written or approved: 4 of metadata only, 4 combined, 2 of two steps, 2 without an answer.
- **Steps:**
  - Export the new recording with `export_recording()` in `auto` mode (`r5.auto.json`). It must **not** go into `evaluation/questions.json`: that would change the retrieval evaluation of spec 006.
  - Tests first: `agent_questions.json` has 12 questions with the counts above, each with its expected answer, tools and dates; the 4 recordings on different days, one closed session and the fixed "now"; the function that compares `steps` with the expected tools and dates, on hand-made examples.
  - `evaluation/agent_eval.py` (plan section 7, P2): a throwaway PostgreSQL with testcontainers, the exported segments through the real `ingest()` with fixed dates, `ask_agent()` with the fixed "now" on the 12 new and the 24 old questions, and `/ask` on the 24 old ones over the same chunks. It writes the tools and dates, right or wrong, LLM calls, tokens and time to `results/`, and a sheet to read the answers.
  - Run it (by hand, asked before running). Marco reads the answers and gives each its verdict.
  - Replace the cost estimate of spec R4 with the real numbers.
- **Done when:** spec section 5 has the results and the decision of AC-6.5: at least 10 of 12 right tools and dates, at least 10 of 12 right answers, at least 14 right on the old ones and the 4 unanswerable ones without an answer. IF it doesn't pass, THEN Marco decides: improve and run again, or accept and say why.
- **Commits:** `feat(evaluation): 12 questions and the agent evaluation`, then `docs(spec): results of the agent evaluation and the gate`.
- **Done 2026-12-31:** 12 questions approved, a meeting of 75 s recorded (`r5`), the script and its tests. Before paying, the whole script ran with a fake LLM and the real embedder, and it caught planted mistakes. Two real runs, 0.0854 USD together. Run 1 didn't pass (12 of 20 on the old questions): in 5 of them the LLM answered "I don't know" without searching. Decided: ask once more and force a tool (`fix(agent): force a tool when the LLM answers without using one`; AC-1.4 and AC-4.2 changed). Run 2 passed: 11, 11, 16 and 4 of 4. Only one of the new right answers is certainly due to the change; the rest is variation between runs (spec section 5, G10). The real costs replaced the estimate of R4.

### T11. Close the spec
- **Closes:** AC-7.2, AC-7.3, all · **Depends on:** T1-T10.
- **Files:** `docs/architecture.md`, `specs/006-ask/spec.md`, `specs/007-agent/spec.md`, `CLAUDE.md`, the cheat sheet, Marco's private `docs/ask.md` and `docs/theory/`.
- **Steps:**
  - Memory with the method of `docs/architecture.md` section 10 (30 MB upload, 2 GiB, no swap, a throwaway compose project with `-p`, never `down -v` on the real one). Record it there. IF the peak is over 1950 MiB, THEN Marco decides before merging (AC-7.3).
  - `docs/architecture.md`: section 5, the built agent; section 6, what it sends (the metadata row; dates now leave the server too).
  - `specs/006-ask/spec.md`: how the out-of-scope row that points to `007-agent` was resolved (time ranges inside a recording were not, Q5).
  - Spec 007: "Passes today?" for every criterion, status "Done".
  - Cheat sheet: the evaluation and live-test commands. `CLAUDE.md` section 4. The pull request description, ready for review.
- **Done when:** the full suite passes locally and in CI; every criterion is Yes or names the by-hand run that checks it.
- **Commits:** `docs: amend constitution to v4.8.0, 3 GiB of memory`, then `docs(spec): close spec 007`
- **Done 2026-12-31:** the memory passed the limit of AC-7.3. In the first measurement with 2 GiB the server died during the third 30 MB upload. Five more measurements, two of them with the code of `main`, showed that the agent adds about 7 MiB and that the peak comes from the transcription. Decided: 3 GiB (ADR 0007, "Changes"; constitution v4.8.0); five uploads in a row then peaked at 2006 MiB. `docs/architecture.md` sections 1, 5, 6 and 10; the out-of-scope rows of specs 006 and 005 that pointed to `007-agent`; every traceability row is Yes. Final review of the branch's code: no bug found. Full suite: 702 passed, 0 skipped, 15 deselected (5 benchmarks, 10 live runs). CI runs when the branch is pushed.

---

## Coverage

All 45 criteria of spec section 4. **Bold** = the task that closes the criterion; the others do a part of it.

| Requirement | Criterion → tasks |
|---|---|
| R1 | AC-1.1 **T7** · AC-1.2 **T7** · AC-1.3 **T7** · AC-1.4 **T7** · AC-1.5 **T7** · AC-1.6 T7, **T8** |
| R2 | AC-2.1 **T4** · AC-2.2 **T3** · AC-2.3 **T3** · AC-2.4 **T4** · AC-2.5 **T4** |
| R3 | AC-3.1 **T8** · AC-3.2 **T8** · AC-3.3 **T8** · AC-3.4 T4, **T8** · AC-3.5 T3, **T8** · AC-3.6 T2, **T5** · AC-3.7 T2, T3, **T8** · AC-3.8 **T5** · AC-3.9 T4, **T8** |
| R4 | AC-4.1 **T6** · AC-4.2 **T6** · AC-4.3 T6, **T7** · AC-4.4 T4, T6, **T7** · AC-4.5 **T7** · AC-4.6 T6, **T7** · AC-4.7 **T7** |
| R5 | AC-5.1 T4, T5, **T8** · AC-5.2 T4, **T8** · AC-5.3 T3, **T8** · AC-5.4 T4, **T8** · AC-5.5 T4, **T6** · AC-5.6 **T5** · AC-5.7 **T7** · AC-5.8 **T9** · AC-5.9 **T9** |
| R6 | AC-6.1 T7, **T8** · AC-6.2 T7, **T8** · AC-6.3 **T10** · AC-6.4 **T10** · AC-6.5 **T10** |
| R7 | AC-7.1 **T1** · AC-7.2 **T11** · AC-7.3 **T11** · AC-7.4 T1, **T5** |

## Changes to the plan's table
Section 9 of the plan gives the order; three details changed while writing the tasks:
- **AC-2.4 (the threshold) moved from T3 to T4.** The tool applies it, not `search_chunks()`, as `/ask` does today.
- **Recordings found only by a search (T4, T8).** AC-6.1 wants the duration and the state in a recording citation, but a search doesn't read them. T8 adds them.
- **`s1` can't be cited until T8.** So the agent of T7 cites fragments only.
