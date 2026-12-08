"""The pairwise voice judge (docs/architecture.md, "The pairwise judge").

Two replies to one user message, and which one follows the voice rubric better. The pass/fail
voice judge can't show an improvement once Pedro passes nearly every case; this can.

- **Holistic.** One call sees every dimension of the voice rubric and gives one verdict, so a pair
  costs two calls, not ten. It says which reply is better, not on which dimension.
- **Both orders.** Each pair is judged with A shown first and with B shown first. A reply wins only
  when both orders pick it; anything else is a tie, and a pair whose two verdicts differ is counted
  as flipped, the measured position bias.
- **Blind.** The judge sees the user's message and the two replies as `reply_1` and `reply_2`,
  nothing else: never which model, prompt or report produced them.

Its instructions are a versioned preamble, `rubrics/pairwise/v<N>.md`, followed by the voice
rubric's dimension sections, reused rather than copied so the two can't drift. Both hashes are
recorded wherever its verdicts are. The plumbing is the voice judge's: pydantic-ai with structured
output, priced from the catalogue and charged to the run's `CostGuard`.
"""

import hashlib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from agent.models.binding import ModelRef
from agent.models.pricing import CHARS_PER_TOKEN, cost_usd
from agent.models.types import Usage
from agent_evals.cost import CostGuard
from agent_evals.judge import MAX_OUTPUT_TOKENS, JudgeConfig, usage_of
from agent_evals.rubrics import RUBRICS_DIR, Rubric, RubricError, strip_leading_comment
from pydantic import BaseModel
from pydantic_ai import Agent

Shown = Literal["reply_1", "reply_2", "tie"]
Outcome = Literal["a", "b", "tie"]

_TASK = (
    "Compare the two replies below to the same user message on the voice in your instructions. "
    "Fill in `reason` first, then `verdict`."
)
# What each order's verdict means for A and B.
_A_FIRST: dict[str, Outcome] = {"reply_1": "a", "reply_2": "b", "tie": "tie"}
_B_FIRST: dict[str, Outcome] = {"reply_1": "b", "reply_2": "a", "tie": "tie"}

# Input each call carries that its characters don't count: the output tool's schema, the
# provider's tool-use system prompt, and the undercount of CHARS_PER_TOKEN on text full of
# figures. Set from the 2026-12-08 comparison, where every pair needed up to ~650 tokens more
# than its characters per call, with a margin; raise it if a comparison's cost passes its estimate.
EXTRA_INPUT_TOKENS_PER_CALL = 700


class PairwiseVerdict(BaseModel):
    """The judge's answer. Field order is the order it's written in: reason before verdict."""

    reason: str
    verdict: Shown


@dataclass(frozen=True)
class Preamble:
    version: int
    # The text the judge is sent: the file without its leading maintainers' comment.
    text: str
    # SHA-256 hex of the whole file, comment included.
    sha256: str

    @property
    def ref(self) -> str:
        return f"pairwise/v{self.version}"


@dataclass(frozen=True)
class OrderVerdict:
    """One call's verdict, as the judge gave it for the order it was shown."""

    verdict: Shown
    reason: str


@dataclass(frozen=True)
class PairVerdict:
    outcome: Outcome
    # The two orders disagreed: the verdict depended on which reply came first.
    flipped: bool
    a_first: OrderVerdict
    b_first: OrderVerdict
    cost_usd: Decimal


def load_preamble(version: int, *, root: Path = RUBRICS_DIR) -> Preamble:
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise RubricError(f"version {version!r} must be an integer of at least 1")
    ref = f"pairwise/v{version}"
    try:
        raw = (root / "pairwise" / f"v{version}.md").read_bytes()
    except OSError as exc:
        raise RubricError(f"{ref}: can't be read ({type(exc).__name__})") from None
    try:
        text = strip_leading_comment(raw.decode("utf-8-sig"), ref)
    except UnicodeDecodeError:
        raise RubricError(f"{ref}: not valid UTF-8") from None
    return Preamble(version, text, hashlib.sha256(raw).hexdigest())


def instructions(rubric: Rubric, preamble: Preamble) -> str:
    """The preamble, then every dimension section of the rubric. The rubric's own preamble is
    left out: it tells the judge it grades one reply."""
    sections = "\n\n".join(d.text.strip() for d in rubric.dimensions)
    return f"{preamble.text.strip()}\n\n{sections}\n"


def resolve(a_first: Shown, b_first: Shown) -> tuple[Outcome, bool]:
    """The pair's outcome from its two verdicts, and whether they disagreed. A win needs both."""
    first, second = _A_FIRST[a_first], _B_FIRST[b_first]
    return (first if first == second else "tie"), first != second


class PairwiseJudge:
    def __init__(
        self,
        rubric: Rubric,
        preamble: Preamble,
        config: JudgeConfig,
        *,
        guard: CostGuard | None = None,
    ):
        self.rubric = rubric
        self.preamble = preamble
        self.config = config
        self.guard = guard
        self._instructions = instructions(rubric, preamble)

    async def compare(self, message: str, reply_a: str, reply_b: str) -> PairVerdict:
        """One pair: two calls, A shown first and then B shown first."""
        a_first, cost_1 = await self._judge(message, reply_a, reply_b)
        b_first, cost_2 = await self._judge(message, reply_b, reply_a)
        outcome, flipped = resolve(a_first.verdict, b_first.verdict)
        return PairVerdict(outcome, flipped, a_first, b_first, cost_1 + cost_2)

    async def _judge(
        self, message: str, reply_1: str, reply_2: str
    ) -> tuple[OrderVerdict, Decimal]:
        if self.guard is not None:
            self.guard.check()
        agent = Agent(
            self.config.model,
            output_type=PairwiseVerdict,
            instructions=self._instructions,
            model_settings={"max_tokens": MAX_OUTPUT_TOKENS},
        )
        result = await agent.run(_prompt(message, reply_1, reply_2))
        cost = cost_usd(usage_of(result.usage), self.config.model_ref.pricing)
        if self.guard is not None:
            self.guard.add(cost)
        return OrderVerdict(result.output.verdict, result.output.reason), cost


def estimate_compare_cost(
    rubric: Rubric,
    preamble: Preamble,
    message: str,
    reply_a: str,
    reply_b: str,
    *,
    model_ref: ModelRef,
) -> Decimal:
    """One pair's two calls, priced high on purpose: the real instructions and replies by length
    plus `EXTRA_INPUT_TOKENS_PER_CALL`, and output at the `max_tokens` cap. A comparison's reasons
    are longer than a per-dimension verdict's, and pricing the output at an expected length came
    in at about two thirds of the real cost (2026-12-08 runs). The replies already exist, so no
    placeholder is needed."""
    chars = len(instructions(rubric, preamble)) + len(_prompt(message, reply_a, reply_b))
    usage = Usage(
        input_tokens=chars // CHARS_PER_TOKEN + EXTRA_INPUT_TOKENS_PER_CALL,
        output_tokens=MAX_OUTPUT_TOKENS,
    )
    return 2 * cost_usd(usage, model_ref.pricing)


def _prompt(message: str, reply_1: str, reply_2: str) -> str:
    return (
        f"{_TASK}\n\n<user_message>\n{message}\n</user_message>\n\n"
        f"<reply_1>\n{reply_1}\n</reply_1>\n\n<reply_2>\n{reply_2}\n</reply_2>\n"
    )
