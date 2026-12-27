# Retrieval evaluation (spec 006 R1)

By-hand evaluation of the search behind `/ask`: `questions.json` is the answer key, `export_segments.py` transcribes the recordings into `segments/`, and `metrics.py` has the hit rate and MRR. `ask_eval.py` asks the same questions through the real API and LLM (AC-4.7); it needs the API running and costs a little. See `specs/006-ask/plan.md` section 2.

## Credits and licence

The recordings are Wikipedia articles read aloud. The links point to the current version of each article on 2026-12-26.

| Recording | Article |
|---|---|
| `recordings/guacamayo_barbazul.mp3` | [Ara glaucogularis](https://es.wikipedia.org/w/index.php?oldid=172252717), Spanish Wikipedia |
| `recordings/guacamayo_jacinto.mp3` | [Anodorhynchus hyacinthinus](https://es.wikipedia.org/w/index.php?oldid=175428711), Spanish Wikipedia |
| `recordings/motores_turbofan.mp3` | [Turbofán](https://es.wikipedia.org/w/index.php?oldid=166258145), Spanish Wikipedia |
| `recordings/porsche_919_hybrid_en.mp3` | [Porsche 919 Hybrid](https://en.wikipedia.org/w/index.php?oldid=1389012861), English Wikipedia |

The articles are by the Wikipedia contributors (listed in each article's history) and licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Changes: the text was read aloud, then transcribed and machine-translated by Whisper. The recordings and the files in `segments/` are shared under the same licence, CC BY-SA 4.0.
