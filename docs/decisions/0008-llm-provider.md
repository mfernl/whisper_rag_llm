# 0008 — LLM provider and model for `/ask`, the agent and RAGAS

- Status: Accepted 2026-12-20 (proposed and answered the same day)
- Date: 2026-12-20
- Constitution: v4.3.0 → v4.4.0 (MINOR: section 1 fills the "LLM: provider and model TODO"; no existing spec becomes non-compliant; confirmed in Q6)
- Changes: `specs/constitution.md` section 1 (the LLM row), `requirements.txt` (the LangChain integration package, pinned in spec 006), `.env` and the Cloud Run secrets (one more secret), `docs/architecture.md` (the `/ask` data flow), the notes for spec 010 in `CLAUDE.md` section 6

## Context
- Constitution section 1 leaves the LLM open: *"called through an external API. Provider and model version: TODO"*. Spec 006 (`/ask` with citations) needs it, then spec 007 (a LangGraph agent, which needs **tool calling** and, for citations, **structured output**) and spec 008 (RAGAS, where an LLM is also the **judge**).
- ADR 0007 fixes the deployment: Cloud Run, 2 GiB, 1 vCPU, at most 1 instance, with Whisper `tiny` and MiniLM in memory. A local LLM does not fit, so the model is reached through an API. ADR 0007 also sets a **1 EUR monthly budget** on the Google billing account.
- Constitution section 5 ("Third parties"): only text (retrieved chunks and the question) goes to the LLM provider; audio and embeddings never leave the server.
- The project should be finished by 2027-01-15, so the models used must be available, and priced as below, in January 2027.
- Options compared (at least one per family, as asked): Anthropic Claude (a small model, plus a stronger one as a judge candidate), OpenAI (two small models), Google Gemini (with its free tier), and an open-weight model served by an API (Mistral Small 4). Groq was also checked: its pricing page no longer lists per-model prices ([groq.com/pricing](https://groq.com/pricing), checked 2026-12-20), so it is left out.

What the documentation says (checked 2026-12-20). Prices are USD per 1M tokens, standard tier, no batch or cache discounts. Claude facts come from the Claude platform docs (read through Anthropic's documentation server). The other pages were read through a fetch tool that summarises them, so re-check prices before the setup (Claude's caveat).

| Fact | Source |
|---|---|
| **Claude Haiku 5.5** (`claude-haiku-5-5`, released 2026-10-07, retirement not before 2027-10-07): $0.10 input / $0.50 output for prompts up to 100,000 tokens ($0.50 / $2.50 above); 1M context; adaptive thinking on by default, default effort `medium` | [Haiku 5.5 overview](https://platform.claude.com/docs/en/models/haiku-5-5/overview), [pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| **Claude Sonnet 5.5**: $2 / $10 | [pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| Claude 4.7 and later models use a tokenizer that produces about 30 % more tokens for the same text | [pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| Claude API: no free tier, no free credits; credits are bought in the Console, minimum 5 USD | [pricing, FAQ](https://platform.claude.com/docs/en/about-claude/pricing#are-there-free-tiers-or-trials) |
| Claude API data: *"Retained data is never used for model training without your express permission"*; prompts and outputs are not retained by default (except "Covered Models", which Haiku 5.5 is not listed as) | [API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention) |
| Claude data residency: `inference_geo` accepts only `"global"` (default) and `"us"`; workspace geo (storage) is only `"us"`. **No EU option** | [data residency](https://platform.claude.com/docs/en/manage-claude/data-residency) |
| Claude structured outputs (`output_config.format`) and strict tool use are available on all current models, Haiku 5.5 included | [structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) |
| **OpenAI GPT-6 Luna**: $0.10 / $0.50 (short context, up to 272,000 input tokens), cached input $0.01; 1.05M context; function calling listed. **gpt-5.4-nano**: $0.20 / $1.25 | [pricing](https://developers.openai.com/api/docs/pricing), [models](https://developers.openai.com/api/docs/models) |
| OpenAI API: no free tier listed on the pricing or models pages | same pages |
| OpenAI API data is not used for training unless you opt in; abuse-monitoring logs kept up to 30 days | [data controls](https://developers.openai.com/api/docs/guides/your-data) |
| OpenAI EU data residency (`eu.api.openai.com`, project region set at creation): only for eligible organisations ("contact sales"); +10 % for models released on or after 2026-03-05 | [data residency](https://developers.openai.com/api/docs/guides/data-residency) |
| **Gemini 3.1 Flash-Lite**: free tier available; paid $0.25 / $1.50. **Gemini 3.6 Flash**: free tier available; paid $0.75 / $3.75 until 2026-12-31, **$1.50 / $7.50 from 2027-01-01**. Output prices include thinking tokens | [Gemini API pricing](https://aistudio.google.com/docs/pricing) |
| Gemini free tier ("Unpaid Services"): data used to improve Google products, and human reviewers may read it. Paid: not used to improve products. **In the EEA, Switzerland and the UK the paid data terms apply to unpaid quota too**, but there *only Paid Services may be used when making API clients available to users* | [Gemini API terms](https://aistudio.google.com/docs/terms) |
| AI Studio used with an active billing account counts as Paid Services | [Gemini API terms](https://aistudio.google.com/docs/terms) |
| Gemini free-tier rate limits are not published for these models; they are shown in the AI Studio dashboard | [rate limits](https://aistudio.google.com/docs/rate-limits) |
| Gemini API (AI Studio) has no data residency; Vertex AI regional endpoints do (Frankfurt `europe-west3`, or the `eu` multi-region); which models each region serves must be checked | [Vertex AI data residency](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/learn/data-residency), [locations](https://docs.cloud.google.com/vertex-ai/docs/general/locations) |
| **Mistral Small 4**: Apache 2.0 open weights, 119B mixture-of-experts (6.5B active), 256K context, function calling and structured outputs; API $0.15 / $0.60 | [model page](https://docs.mistral.ai/models/mistral-small-4-0-26-03), [announcement](https://mistral.ai/news/mistral-small-4/), [API pricing](https://docs.mistral.ai/inference/pricing) |
| Mistral free mode: the docs disagree on whether it allows API calls (one page says no API usage, error 402; the quickstart says yes, with limits); free-mode data may be used for training unless you opt out | [usage limits](https://docs.mistral.ai/admin/billing-usage/usage-limits), [quickstart](https://docs.mistral.ai/en/getting-started/quickstarts/studio/activate-and-generate-api-key), [training opt-out](https://help.mistral.ai/en/articles/455207-can-i-opt-out-of-my-input-or-output-data-being-used-for-training) |
| Mistral data is hosted in the EU by default (with possible transfers to sub-processors); EU endpoint `api.eu.mistral.ai`, regional endpoints +10 % | [where data is stored](https://help.mistral.ai/en/articles/347629-where-do-you-store-my-data-or-my-organization-s-data), [regional inference](https://docs.mistral.ai/inference/regional-inference) |
| LangChain packages: `langchain-anthropic`, `langchain-openai`, `langchain-google-genai`, `langchain-mistralai`; all four chat models support tool calling and structured output. `langchain` 1.7.0 needs Python 3.11 or newer | [providers](https://docs.langchain.com/oss/python/integrations/providers/overview), [chat models](https://docs.langchain.com/oss/python/integrations/chat), [PyPI: langchain](https://pypi.org/project/langchain/) |
| RAGAS 0.4.4: one `llm_factory` for all providers; OpenAI, Anthropic and Google are direct providers (Google goes through the LiteLLM adapter), others through LiteLLM. Its core dependencies include `openai` and `langchain_openai` | [customise models](https://docs.ragas.io/en/stable/howtos/customizations/customize_models/), [LLM adapters](https://docs.ragas.io/en/stable/howtos/llm-adapters/), [PyPI: ragas](https://pypi.org/project/ragas/) |
| RAGAS gotcha: metrics that need embeddings default to OpenAI embeddings unless embeddings are passed explicitly | [issue report](https://github.com/arpieb/ragas-ng/issues/190) |
| An LLM judge tends to favour answers written by itself ("self-enhancement bias") | [Zheng et al. 2023, *Judging LLM-as-a-Judge*](https://arxiv.org/abs/2306.05685) |

## Options

| Option | $ in / out per 1M | Free tier (training on free data?) | EU data residency | LangChain package | Tool calling / structured output | Fitness as RAGAS judge (Claude's judgment) |
|---|---|---|---|---|---|---|
| **A. Claude Haiku 5.5** | 0.10 / 0.50 | No (prepaid credits, min 5 USD). API data not used for training | No (global or US only) | `langchain-anthropic` | Yes / yes, plus strict tool use | Direct RAGAS provider. A small model: fine for simple verdicts, weaker on subtle ones; judging its own answers adds self-preference |
| A'. Claude Sonnet 5.5 (judge only) | 2 / 10 | Same as A | No | `langchain-anthropic` | Yes / yes | Stronger judge, but 20 times Haiku's price (see costs) |
| **B. OpenAI GPT-6 Luna** | 0.10 / 0.50 | None listed. API data not used for training | Only with sales approval, +10 % | `langchain-openai` | Function calling yes; structured output through LangChain yes (not stated on the model page) | RAGAS's best-documented provider, already a RAGAS dependency |
| B'. OpenAI gpt-5.4-nano | 0.20 / 1.25 | Same as B | Same as B | `langchain-openai` | Yes (through LangChain) | Same as B, costs about twice as much |
| **C. Gemini 3.1 Flash-Lite** | 0.25 / 1.50 | Yes. Free data used for training and human review, **except in the EEA, Switzerland and the UK** | Not on the Gemini API; yes on Vertex AI (regional endpoints) | `langchain-google-genai` | Yes / yes | Direct RAGAS provider (via LiteLLM). A different model family from A or B, so no self-preference if used only as the judge |
| C'. Gemini 3.6 Flash | 1.50 / 7.50 from 2027-01-01 | Same as C | Same as C | `langchain-google-genai` | Yes / yes | Stronger than Flash-Lite; a good free judge if the free tier's limits allow (unknown) |
| **D. Mistral Small 4** (open weights) | 0.15 / 0.60 | Unclear for the API (docs disagree); free data used for training unless opted out | Yes, EU by default; EU endpoint +10 % | `langchain-mistralai` | Yes / yes | Only through LiteLLM in RAGAS (not shown for Mistral in the RAGAS docs) |

## Cost estimate
Assumptions (Claude's estimate, to be replaced by the `usage` numbers of the first real calls):
- **One `/ask` call**: 5 chunks of about 100 words = 500 words ≈ 670 tokens (about 0.75 words per token for English, [OpenAI: what are tokens](https://help.openai.com/en/articles/4936856-what-are-tokens-and-how-to-count-them)), about 870 with Claude's newer tokenizer; plus chunk ids and timestamps (~50), a system prompt with the citation rules (~300) and the question (~30). Rounded up to **1,500 input tokens** to cover tokenizer differences, Spanish transcripts (more tokens per word) and a tool definition. **300 output tokens**. Thinking tokens are billed as output: the "with thinking" column adds 600.
- **One RAGAS run**: 20 question/answer pairs, 4 metrics (faithfulness, answer relevancy, context precision, context recall). The RAGAS docs do not give a number of LLM calls per sample; assumed **about 10 judge calls per pair** (faithfulness splits the answer into statements, then checks them; context precision judges each of the 5 chunks), each about 2,000 input tokens (instructions, examples, chunks, answer) and 300 output. Per run: 20 generations (30,000 in / 6,000 out) + 200 judge calls (400,000 in / 60,000 out) ≈ **430,000 input and 66,000 output tokens**. Test-set generation by RAGAS is not included (the questions are written by hand).
- Amounts in USD. For this order-of-magnitude check, 1 USD ≈ 1 EUR (Claude's simplification).

| Option | 100 `/ask` calls | 100 calls, with thinking | 1 RAGAS run (same model as judge) | 5 RAGAS runs |
|---|---|---|---|---|
| A. Claude Haiku 5.5 | 0.03 | 0.06 | 0.08 | 0.38 |
| A'. Claude Sonnet 5.5 | 0.60 | 1.20 | **1.52** | 7.60 |
| B. GPT-6 Luna | 0.03 | 0.06 | 0.08 | 0.38 |
| B'. gpt-5.4-nano | 0.07 | 0.14 | 0.17 | 0.85 |
| C. Gemini 3.1 Flash-Lite, paid | 0.08 | 0.17 | 0.21 | 1.03 |
| C'. Gemini 3.6 Flash, paid (2027 price) | 0.45 | 0.90 | **1.14** | 5.70 |
| C / C', free tier | 0 | 0 | 0 (if the limits allow) | 0 |
| D. Mistral Small 4 | 0.04 | 0.08 | 0.10 | 0.52 |

Against the 1 EUR budget (Claude's reading):
- **Every small model fits easily**: a month of development (a few hundred `/ask` calls, the spec 007 agent at about 3 LLM calls per question, a handful of RAGAS runs) stays well under 1 USD with A, B or D.
- **A stronger model as the judge does not fit**: one RAGAS run with Sonnet 5.5 or paid Gemini 3.6 Flash already costs more than 1 EUR.
- The 1 EUR budget in ADR 0007 is on the Google billing account. Only option C (paid) is billed there. Anthropic, OpenAI and Mistral bill separately; with Anthropic's prepaid credits, the 5 USD minimum purchase is also the most that can ever be spent (calls fail when the credit runs out), which is a harder cap than Google's alerts-only budget.

## How the API key is stored
- **Locally**: in `.env` (git-ignored), under the name the provider's SDK reads by default (for option A, `ANTHROPIC_API_KEY`, which `langchain-anthropic` also reads). Compose passes it to the API container with the existing `env_file`. Constitution section 5: never in git, never in logs, never returned to a client.
- **Tests and CI**: the tests replace the LLM with a fake, so CI needs no key. If a live check is ever added, it is marked like the benchmarks and run by hand.
- **Cloud Run (spec 010)**: a third secret in Google Secret Manager, exposed as the same environment variable and pinned to a version, as ADR 0007 decision 7 does for `SECRET_KEY` and `POSTGRES_PASSWORD`. Three secrets stay inside Secret Manager's free tier (6 active secret versions, ADR 0007).
- **At the provider**: a key used only by this project, so it can be revoked alone; any automatic top-up of credits left off (check the billing page during setup).

## Recommendation (Claude's judgment, not a decision)
Conflict of interest: Claude is made by Anthropic and option A is Anthropic's. The tables above are what to weigh; the reasons below say which facts the pick rests on.

1. **Generator and agent (specs 006 and 007): Claude Haiku 5.5** (`claude-haiku-5-5`) through `langchain-anthropic`, starting at `effort: "low"` and raised only if the answers need it.
   - Cheapest, tied with GPT-6 Luna; tool calling, strict tool use and structured outputs are documented for this exact model.
   - API data is not used for training, with no free tier whose terms change that.
   - Prepaid credits put a hard ceiling on spend, which the Google budget alone does not.
   - It is available until at least 2027-10-07, past the project's end.
   - GPT-6 Luna is an equally good choice on these facts (same price; RAGAS's default provider). Mistral Small 4 is the choice if EU hosting or open weights matter (Q4).
2. **RAGAS judge (spec 008): a different, stronger model than the generator**, to avoid self-preference (Zheng et al. 2023):
   - First choice, **if the developer is in the EEA, Switzerland or the UK** (so the free tier's data is not used for training): **Gemini 3.6 Flash on the free tier**, 0 EUR. Running the evaluation is not making an API client available to users, so the free tier seems allowed for it (Claude's reading of the terms, to check). The deployed `/ask` never uses Gemini. Use a Google Cloud project **without** billing for this key, because AI Studio with an active billing account counts as paid.
   - Otherwise: **Haiku 5.5 as its own judge** (about 0.08 USD per run), with the developer reading a sample of its verdicts to check them. Sonnet 5.5 or paid Gemini 3.6 Flash only for one final run, accepting about 1.5 USD.
3. **RAGAS embeddings: pass MiniLM explicitly** (the model the app already uses), so answer relevancy does not fall back to OpenAI embeddings: that would send text to a provider nobody chose.

## Decision (2026-12-20, the developer's answers in "Answered questions")
1. **Generator and agent (specs 006 and 007): Claude Haiku 5.5** (`claude-haiku-5-5`) through `langchain-anthropic`, starting at `effort: "low"`.
2. **RAGAS judge (spec 008): Gemini on the free tier**, a different model family from the generator. Gemini 3.6 Flash first, as recommended; spec 008 confirms the model against the free tier's rate limits (Gemini 3.1 Flash-Lite if 3.6 Flash's limits are too low). The key comes from a Google Cloud project without billing. The developer is in the EEA, so the free tier's data is not used for training.
3. **RAGAS embeddings: MiniLM**, passed explicitly.
4. **No EU data residency requirement.** Whoever runs the project uses their own Anthropic key; only the Cloud Run demo sends transcript chunks to Anthropic (inference "global"), and the README and the `/ask` description say so.
5. **Budget:** the Anthropic account is a separate ceiling: 5 USD of prepaid credits (the minimum purchase, which is also the most that can be spent), targeting about 1 EUR a month. The 1 EUR Google budget (ADR 0007) stays for Google Cloud.

## Consequences
- One new paid account (Anthropic Console, 5 USD of credits), separate from the Google billing account. Possibly a second Google Cloud project, without billing, for the Gemini judge key.
- Transcript chunks leave the EU: Anthropic's inference runs "global", and stored data (where any is kept) is in the US. The README and the `/ask` endpoint description say so (constitution section 5 already asks to name the third party).
- Specs 006 and 007 code against LangChain's chat-model interface, so changing provider later means changing the package and one constructor, not the graph (Claude's judgment).
- Constitution section 1 gets LLM rows (v4.4.0): the generator (provider, model id; the `langchain-anthropic` version is pinned when spec 006 adds it, as the MiniLM row waited for spec 005) and the RAGAS judge (not in the image).

## Answered questions
Answered by the developer (Marco) on 2026-12-20.
- **Q1 Generator**: Claude Haiku 5.5 (recommended), GPT-6 Luna, or Mistral Small 4? → **Claude Haiku 5.5.**
- **Q2 Judge**: Gemini 3.6 Flash on the free tier, Haiku 5.5 judging itself, or a paid stronger model for the final run only? → **Gemini on the free tier** (see Decision 2 for the model).
- **Q3 Free tier and training**: is a free tier whose data may be used for training acceptable for the evaluation set? Does it matter that the evaluation uses your own recordings only? Are you (and the Google account) in the EEA, Switzerland or the UK, where Gemini's free tier is not used for training? → **The evaluation uses recordings the developer picks, and he is in the EEA**, so the free tier's paid-like data terms apply.
- **Q4 EU data residency**: is it a requirement for the demo (transcripts can contain personal data)? If yes, only Mistral (EU by default) or Gemini on Vertex AI regional endpoints qualify among these options. → **No.** People who run the project use their own key; only the Cloud Run demo sends text to Anthropic, which the README must state.
- **Q5 Budget**: does the 1 EUR monthly budget cover the LLM too, or does the LLM get its own ceiling (for example the 5 USD of prepaid credits)? → **Its own ceiling:** the 5 USD minimum purchase is fine; about 1 EUR a month is the target.
- **Q6 Constitution version**: MINOR? → **Yes, MINOR:** v4.3.0 → v4.4.0 (the draft said v4.2.0, written before v4.2.0 and v4.3.0 were used by spec 005).

## Note of 2027-01-02: the judge and its embeddings (spec 008)
- **The judge is `gemini-3.5-flash-lite`,** not Gemini 3.6 Flash. The free limits decide it: 3.6 Flash was reported with 20 requests a day, and the evaluation needs about 990, so it would take 50 days. Gemini 3.5 Flash-Lite has 15 a minute, 250,000 tokens a minute and 500 a day (read in the developer's AI Studio dashboard on 2027-01-02). The second choice above, 3.1 Flash-Lite, may be shut down from 2027-05-07; 3.5 Flash-Lite has no shutdown date ([deprecations](https://aistudio.google.com/docs/deprecations)).
- **It is a smaller model than the first choice,** so spec 008 checks it against verdicts that a person already accepted before its scores are used (spec 008 R1).
- **The embeddings are `multilingual-e5-small`,** not MiniLM: it is the app's model since ADR 0009. They are still passed explicitly and run locally.
- Constitution: v4.8.0 → v4.9.0 (MINOR: the judge's row in section 1, and the evaluation's data in section 5).

## Still to verify (before or during spec 006)
- Real token counts from the `usage` field of the first calls; replace the estimate above. **Measured 2026-12-27 (spec 006 T11, 24 questions):** 2200 input and 165 output tokens on average, thinking included; about 0.03 USD per 100 `/ask` calls, as estimated.
- How many thinking tokens Haiku 5.5 spends at `effort: "low"` on a typical question.
- The number of judge calls per RAGAS sample, from the first run's usage.
- Gemini's free-tier rate limits for the judge model (AI Studio dashboard; **read on 2027-01-02**, see the note above), and that a key from a project without billing stays on the free tier.
- Prices again at setup (they change; Gemini 3.6 Flash doubles on 2027-01-01).
