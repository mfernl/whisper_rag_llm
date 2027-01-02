"""The real judge: RAGAS's metrics, with Gemini as their LLM (spec 008, plan section 5.2).

Adapter: RAGAS asks for an LLM and an embedding model with its own shape, and the evaluation asks
for a Judge (judge.py). The classes of this file put the three together. It is the only file that
imports ragas and openai, and only quality_eval.load_judge() imports it: that takes 12 to 20
seconds, and CI has neither of the two packages.

RAGAS hides errors. If one of the two ratings of answer accuracy fails, it gives the other one as the
result, so a 4 and an error are a perfect 1.0. That is why GeminiLLM checks every reply and keeps the
first error, and RagasJudge raises it when the metric ends.
"""
import asyncio
import os
from contextlib import closing

# Before the import of ragas: no usage statistics, and no copy of the texts to LangSmith, even if
# this terminal has it switched on (AC-7.2).
os.environ["RAGAS_DO_NOT_TRACK"] = "true"
os.environ["LANGSMITH_TRACING_V2"] = "false"   # the first of its four names that LangSmith reads

import openai
import ragas
from pydantic import BaseModel
from ragas.embeddings.base import BaseRagasEmbedding
from ragas.llms.base import InstructorBaseRagasLLM
from ragas.metrics.collections import (AnswerAccuracy, AnswerRelevancy, ContextPrecision,
                                       ContextRecall, Faithfulness)

from app.embeddings import EMBEDDING_MODEL, Embedder, embed_query
from evaluation.judge import CallBudget, JudgeError, Metric, RateLimited, Sample, Score

MODEL = "gemini-3.5-flash-lite"
# Google's address for clients of OpenAI: https://aistudio.google.com/docs/openai
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
# RAGAS's own limit is 1024. The thinking of a model may count inside it, so there is room to spare.
MAX_TOKENS = 4096
TIMEOUT = 60   # seconds; in T5 a reply took 1 to 7

METRICS = {
    Metric.FAITHFULNESS: Faithfulness,
    Metric.ANSWER_ACC: AnswerAccuracy,
    Metric.ANSWER_RELEVANCY: AnswerRelevancy,
    Metric.CONTEXT_RECALL: ContextRecall,
    Metric.CONTEXT_PRECISION: ContextPrecision,
}
# What we change in RAGAS's defaults. max_retries=1 is one try, so a broken rating is not asked for
# again in secret. strictness=1 is one generated question: three would be almost the same one.
SETTINGS = {Metric.ANSWER_ACC: {"max_retries": 1}, Metric.ANSWER_RELEVANCY: {"strictness": 1}}

# The only valid values of these fields of a reply. RAGAS's schemas accept any whole number.
VALID = {"rating": (0, 2, 4), "verdict": (0, 1), "attributed": (0, 1), "noncommittal": (0, 1)}


def check(reply: BaseModel) -> None:
    """Raise JudgeError if a reply has the right shape but a value that would spoil the score."""
    for name, value in reply:
        if name in VALID and value not in VALID[name]:
            raise JudgeError(f"the judge replied {name} = {value}, and only {VALID[name]} are valid")
        if name == "question" and not value.strip():
            raise JudgeError("the judge replied with an empty question")
        for item in value if isinstance(value, list) else ():
            if isinstance(item, BaseModel):   # a list of verdicts: check each one
                check(item)


class GeminiLLM(InstructorBaseRagasLLM):
    """The LLM that RAGAS's metrics call. One generate() is one request, sent when the budget
    allows it (and one more if that was a 429).

    It keeps the replies and the cost of the score in progress, and its first error. After an error
    it sends nothing more until the next start(): the score is already lost, and each request uses
    the quota.
    """

    def __init__(self, key: str, budget: CallBudget, base_url: str, timeout: float):
        self._key, self._budget = key, budget
        # max_retries=0: the client would send a failed request again without telling the budget.
        self._client = openai.OpenAI(api_key=key, base_url=base_url, timeout=timeout,
                                     max_retries=0)
        self.start()

    def start(self) -> None:
        """Begin a new score."""
        self.calls = self.input_tokens = self.output_tokens = 0
        self.replies: list[BaseModel] = []
        self.error: Exception | None = None

    def generate(self, prompt: str, response_model: type[BaseModel]) -> BaseModel:
        """The reply of Gemini to a prompt, as an object of response_model."""
        if self.error is not None:
            raise self.error
        try:
            reply = self._budget.request(lambda: self._send(prompt, response_model))
            check(reply)
            self.replies.append(reply)
            return reply
        except Exception as error:
            self.error = error
            raise

    async def agenerate(self, prompt: str, response_model: type[BaseModel]) -> BaseModel:
        """What the metrics call. It doesn't let others work while it waits, and it doesn't need to:
        the quota allows one request at a time."""
        return self.generate(prompt, response_model)

    def _send(self, prompt: str, response_model: type[BaseModel]) -> BaseModel:
        """Make one request. `from None` in the errors: the original one could have the key, and
        Python would show it too."""
        self.calls += 1
        try:
            completion = self._client.chat.completions.parse(
                model=MODEL, messages=[{"role": "user", "content": prompt}],
                response_format=response_model, max_tokens=MAX_TOKENS)
        except openai.RateLimitError as error:
            raise RateLimited(self._describe(error)) from None
        except (openai.BadRequestError, openai.AuthenticationError,
                openai.PermissionDeniedError) as error:
            # No score can work, so the script ends. Google answers 400, without a reason, to a key
            # that doesn't exist.
            raise SystemExit("Gemini refused the request. The most likely cause is GEMINI_API_KEY "
                             f"in .env. {self._describe(error)}") from None
        except (openai.OpenAIError, ValueError) as error:
            # A 5xx, a timeout, a cut or blocked reply, or (ValueError) one that is not the JSON
            # that was asked for.
            raise JudgeError(self._describe(error)) from None

        if completion.usage:
            self.input_tokens += completion.usage.prompt_tokens
            self.output_tokens += completion.usage.completion_tokens
        parsed = completion.choices[0].message.parsed if completion.choices else None
        if parsed is None:
            raise JudgeError("the judge replied with nothing")
        return parsed

    def _describe(self, error: Exception) -> str:
        """An error in one short line, without the key (AC-7.3). First the key goes out and then the
        text is cut: the other way round, half of a key could stay."""
        text = f"{type(error).__name__}: {error}".replace(self._key, "***")
        return " ".join(text.split())[:300]


class AppEmbedding(BaseRagasEmbedding):
    """The embedding model of the app, for answer relevancy (AC-3.4). It runs on this computer. Both
    texts are questions, so both go through embed_query()."""

    def __init__(self, embedder: Embedder):
        super().__init__()
        self._embedder = embedder

    def embed_text(self, text: str, **options) -> list[float]:
        return embed_query(self._embedder, text).tolist()

    async def aembed_text(self, text: str, **options) -> list[float]:
        return self.embed_text(text)


def _arguments(metric: Metric, sample: Sample) -> dict:
    """The texts of a sample that a metric needs, with the names that RAGAS gives them."""
    texts = {"user_input": sample.question, "response": sample.answer,
             "retrieved_contexts": list(sample.read), "reference": sample.expected}
    needed = {
        Metric.FAITHFULNESS: ("user_input", "response", "retrieved_contexts"),
        Metric.ANSWER_ACC: ("user_input", "response", "reference"),
        Metric.ANSWER_RELEVANCY: ("user_input", "response"),
        Metric.CONTEXT_RECALL: ("user_input", "retrieved_contexts", "reference"),
        Metric.CONTEXT_PRECISION: ("user_input", "retrieved_contexts", "reference"),
    }
    return {name: texts[name] for name in needed[metric]}


def check_every_statement_has_a_verdict(replies: list[BaseModel]) -> None:
    """For faithfulness: the first reply has the statements of the answer, and the second one a
    verdict for each. RAGAS divides by the verdicts that came back, so one that Gemini forgot would
    change the score without a warning."""
    statements, verdicts = (len(reply.statements) for reply in replies)
    if statements != verdicts:
        raise JudgeError(f"the judge found {statements} statements in the answer and gave "
                         f"{verdicts} verdicts")


class RagasJudge:
    """The Judge of the real evaluation. It matches the protocol of judge.py."""

    def __init__(self, key: str, embedder: Embedder, budget: CallBudget,
                 base_url: str = GEMINI_URL, timeout: float = TIMEOUT):
        self._llm = GeminiLLM(key, budget, base_url, timeout)
        self._metrics = {}
        for metric, ragas_metric in METRICS.items():
            parts = {"llm": self._llm, **SETTINGS.get(metric, {})}
            if metric is Metric.ANSWER_RELEVANCY:
                parts["embeddings"] = AppEmbedding(embedder)
            self._metrics[metric] = ragas_metric(**parts)

        settings = {metric.value: dict(SETTINGS.get(metric, {})) for metric in METRICS}
        settings[Metric.ANSWER_RELEVANCY.value]["embeddings"] = EMBEDDING_MODEL
        self.about = {"model": MODEL, "ragas": ragas.__version__, "max_tokens": MAX_TOKENS,
                      "metrics": settings}

    def score(self, metric: Metric, sample: Sample) -> Score:
        """Raises JudgeError (this score failed), QuotaExhausted (stop for today) or SystemExit (the
        key doesn't work)."""
        self._llm.start()
        # Not asyncio.run() nor the score() of RAGAS, which uses it: they keep a Ctrl+C until the
        # metric ends, and the other requests would still be sent.
        with closing(asyncio.new_event_loop()) as loop:
            value = loop.run_until_complete(
                self._metrics[metric].ascore(**_arguments(metric, sample))).value
        if self._llm.error is not None:   # RAGAS hid it
            raise self._llm.error
        if value != value:   # only "not a number" is different from itself
            raise JudgeError("RAGAS gave no number: the judge's reply had nothing to count")
        if metric is Metric.FAITHFULNESS:
            check_every_statement_has_a_verdict(self._llm.replies)
        if metric is Metric.ANSWER_RELEVANCY:
            value = min(value, 1.0)   # a cosine: the rounding can give 1.0000000000000002
        return Score(value, self._llm.calls, self._llm.input_tokens, self._llm.output_tokens)
