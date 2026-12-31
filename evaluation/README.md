# Retrieval evaluation (spec 006 R1)

By-hand evaluation of the search behind `/ask`: `questions.json` is the answer key, `export_segments.py` transcribes the recordings into `segments/`, and `metrics.py` has the hit rate and MRR. `ask_eval.py` asks the same questions through the real API and LLM (AC-4.7); it needs the API running and costs a little. See `specs/006-ask/plan.md` section 2.

## The agent (spec 007 AC-6.3, AC-6.4)

`agent_questions.json` has 12 questions for `POST /agent`, each with its expected answer, tools and dates, plus the fixed dates of the recordings and a fixed "now" (Thursday 2026-12-17). `agent_eval.py` starts a throwaway PostgreSQL, loads the exported segments with those dates, and asks the 12 questions to the agent, and the 24 of `questions.json` to the agent and to `/ask`:

```
python -m evaluation.agent_eval
```

It needs Docker and `ANTHROPIC_API_KEY`, and costs a little (about 100 LLM calls). It checks the tools and the dates by itself; a person reads the answers in `results/<date>-agent.md`. A second run on the same day is saved as `<date>-agent-2`. The results of the two runs of 2026-12-31, and what changed between them, are in `specs/007-agent/spec.md` section 5.

The real-time session (`r5`, `segments/r5.auto.json`) was transcribed once with `export_recording()` in `auto` mode. It is only in `agent_questions.json`: in `questions.json` it would change the retrieval results of spec 006.

## Credits and licence

`recordings/meeting_recording.mp3` is an invented team meeting, written and recorded for this project. The other recordings are Wikipedia articles read aloud. The links point to the current version of each article on 2026-12-26.

| Recording | Article |
|---|---|
| `recordings/guacamayo_barbazul.mp3` | [Ara glaucogularis](https://es.wikipedia.org/w/index.php?oldid=172252717), Spanish Wikipedia |
| `recordings/guacamayo_jacinto.mp3` | [Anodorhynchus hyacinthinus](https://es.wikipedia.org/w/index.php?oldid=175428711), Spanish Wikipedia |
| `recordings/motores_turbofan.mp3` | [Turbofán](https://es.wikipedia.org/w/index.php?oldid=166258145), Spanish Wikipedia |
| `recordings/porsche_919_hybrid_en.mp3` | [Porsche 919 Hybrid](https://en.wikipedia.org/w/index.php?oldid=1389012861), English Wikipedia |

The articles are by the Wikipedia contributors (listed in each article's history) and licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Changes: the text was read aloud, then transcribed and machine-translated by Whisper. The recordings and the files in `segments/` are shared under the same licence, CC BY-SA 4.0.
