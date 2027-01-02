"""The judge: an LLM that reads an answer and gives it a score (spec 008, plan section 5).

Ports and Adapters: the evaluation depends on Judge (the port) and never on RAGAS or Gemini.
The tests use a fake one (conftest.py, fake_judge). CallBudget keeps the requests to the judge
inside the limits of its free tier.
"""
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import Enum
from typing import Protocol, TypeVar
from zoneinfo import ZoneInfo

T = TypeVar("T")


class Metric(Enum):
    """What a score measures. The value is its name in the saved files."""
    FAITHFULNESS = "faithfulness"             # does the answer say only what the LLM read?
    ANSWER_ACC = "answer_accuracy"            # is the answer right, against the expected one?
    ANSWER_RELEVANCY = "answer_relevancy"     # does the answer talk about the question?
    CONTEXT_RECALL = "context_recall"         # did the search find all the expected answer needs?
    CONTEXT_PRECISION = "context_precision"   # are the useful fragments at the top?


@dataclass(frozen=True)
class Sample:
    """One answer, with all that a judge may need to score it."""
    question: str
    answer: str
    read: tuple[str, ...]   # what the LLM read before answering, in the same order
    expected: str


@dataclass(frozen=True)
class Score:
    """A score from 0 to 1, and what it cost to get it."""
    value: float
    calls: int
    input_tokens: int
    output_tokens: int


class JudgeError(Exception):
    """This score failed: it is missing, and the next start tries it again."""


class QuotaExhausted(Exception):
    """No more requests today. Not a JudgeError: the score didn't fail, it was never made."""


class RateLimited(Exception):
    """The service refused one request because of a limit (HTTP 429). Only CallBudget sees it."""


class Judge(Protocol):
    """Anything that can score an answer: the real judge or a test fake."""

    # Who judges, for the scores file (AC-6.4). "model" is always there; the real judge adds its
    # RAGAS version and the settings of each metric. Only what JSON can save: no tuples.
    about: dict

    def score(self, metric: Metric, sample: Sample) -> Score:
        """Raises JudgeError (this score failed) or QuotaExhausted (stop for today). The real judge
        ends the script with SystemExit if its key doesn't work."""
        ...


# --- The quota of the judge (plan section 5.3) ---

QUOTA_ZONE = ZoneInfo("America/Los_Angeles")   # Google's day starts at midnight there
WAIT_AFTER_429 = 60   # seconds: enough if the limit was that of the minute


def quota_day(moment: datetime) -> str:
    """The day of Google's quota to which a moment belongs, such as "2027-01-02"."""
    return moment.astimezone(QUOTA_ZONE).date().isoformat()


class CallBudget:
    """How many requests can still be sent, and when. The judge sends each one through request().

    `calls_today` is what earlier starts of the script already used today. `clock` gives the time
    now, with its time zone, and `sleep` waits some seconds: the tests give fake ones.
    """

    def __init__(self, per_minute: int, per_day: int, calls_today: int,
                 clock: Callable[[], datetime], sleep: Callable[[float], None]):
        self.per_minute, self.per_day = per_minute, per_day
        self._clock, self._sleep = clock, sleep
        self._last: datetime | None = None   # when the last request was sent
        # The requests of each day of the quota: the script can be running at midnight.
        self.by_day = Counter({quota_day(clock()): calls_today})

    @property
    def left_today(self) -> int:
        return max(0, self.per_day - self.by_day[quota_day(self._clock())])

    def starts_again(self) -> datetime:
        """The next midnight of the quota."""
        tomorrow = self._clock().astimezone(QUOTA_ZONE).date() + timedelta(days=1)
        return datetime.combine(tomorrow, time.min, tzinfo=QUOTA_ZONE)

    def require(self, calls: int) -> None:
        """Raise QuotaExhausted if these calls don't all fit in what is left of the day."""
        if calls > self.left_today:
            raise QuotaExhausted(f"only {self.left_today} of the {self.per_day} requests of today "
                                 f"are left, and the next step needs {calls}")

    def request(self, send: Callable[[], T]) -> T:
        """Call send(), which makes one request, when the limits allow it. After a RateLimited it
        waits a minute and tries once more."""
        try:
            return self._send(send)
        except RateLimited:
            self._sleep(WAIT_AFTER_429)
        try:
            return self._send(send)
        except RateLimited as error:
            raise QuotaExhausted("the service refused two requests, one minute apart "
                                 "(429)") from error

    def _send(self, send: Callable[[], T]) -> T:
        self._wait_for_the_minute()
        self.require(1)
        self._last = self._clock()
        self.by_day[quota_day(self._last)] += 1   # before sending: a failed request counts too
        return send()

    def _wait_for_the_minute(self) -> None:
        """Two requests start at least 60 / per_minute seconds apart."""
        if self._last is None:
            return
        wait = 60 / self.per_minute - (self._clock() - self._last).total_seconds()
        if wait > 0:
            self._sleep(wait)
