"""The pairwise voice judge: two replies to one message, judged in both orders.

pydantic-ai's `FunctionModel` stands in for the judge model, so nothing here calls a provider.
"""

import re
from decimal import Decimal

import anyio
import pytest
from agent.models.binding import ModelRef
from agent.models.pricing import CHARS_PER_TOKEN, cost_usd
from agent.models.types import Usage
from agent_evals.cost import CeilingReached, CostGuard
from agent_evals.judge import MAX_OUTPUT_TOKENS, JudgeConfig
from agent_evals.pairwise import (
    EXTRA_INPUT_TOKENS_PER_CALL,
    PairwiseJudge,
    PairwiseVerdict,
    estimate_compare_cost,
    load_preamble,
    resolve,
)
from agent_evals.rubrics import RubricError, load_rubric
from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

RUBRIC = load_rubric("voice", 1)
PREAMBLE = load_preamble(1)


class FakeJudge:
    """Answers every call with the verdict `decide` picks from the two replies it was shown, and
    records what it was sent."""

    def __init__(self, decide=lambda reply_1, reply_2: "tie", usage=None):
        self.decide = decide
        self.usage = usage or RequestUsage(input_tokens=2000, output_tokens=80)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, messages, info: AgentInfo) -> ModelResponse:
        prompt = "".join(
            part.content
            for message in messages
            for part in getattr(message, "parts", ())
            if isinstance(part, UserPromptPart)
        )
        self.calls.append((info.instructions or "", prompt))
        reply_1 = re.search(r"<reply_1>\n(.*?)\n</reply_1>", prompt, re.DOTALL).group(1)
        reply_2 = re.search(r"<reply_2>\n(.*?)\n</reply_2>", prompt, re.DOTALL).group(1)
        verdict = self.decide(reply_1, reply_2)
        args = {"reason": f"judged {verdict}", "verdict": verdict}
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, args)], usage=self.usage
        )


def prefers(better: str):
    """A judge with no position bias: picks the reply that is `better`, wherever it's shown."""
    return lambda r1, r2: "reply_1" if r1 == better else "reply_2" if r2 == better else "tie"


def always(verdict: str):
    """A judge that ignores the replies: pure position bias."""
    return lambda r1, r2: verdict


def judge(fake: FakeJudge, ref: ModelRef, guard: CostGuard | None = None) -> PairwiseJudge:
    return PairwiseJudge(RUBRIC, PREAMBLE, JudgeConfig(ref, FunctionModel(fake)), guard=guard)


def compare(j: PairwiseJudge, message: str, reply_a: str, reply_b: str):
    return anyio.run(j.compare, message, reply_a, reply_b)


# --- The preamble ---


def test_the_preamble_loads_with_the_hash_of_its_whole_file():
    import hashlib

    from agent_evals.rubrics import RUBRICS_DIR

    raw = (RUBRICS_DIR / "pairwise" / "v1.md").read_bytes()
    assert PREAMBLE.ref == "pairwise/v1"
    assert PREAMBLE.sha256 == hashlib.sha256(raw).hexdigest()
    assert "<!--" not in PREAMBLE.text


def test_a_missing_preamble_is_an_error(tmp_path):
    with pytest.raises(RubricError, match="pairwise/v7"):
        load_preamble(7, root=tmp_path)


def test_the_judge_is_sent_the_preamble_then_every_voice_dimension(priced_model_ref):
    fake = FakeJudge()

    compare(judge(fake, priced_model_ref), "How am I doing?", "Up 4%.", "Up 4%, nice.")

    instructions = fake.calls[0][0]
    assert instructions.startswith(PREAMBLE.text.strip())
    for dimension in RUBRIC.dimensions:
        assert dimension.text.strip() in instructions
    # The single-reply preamble of voice/v1 would contradict the pairwise task.
    assert RUBRIC.preamble.strip() not in instructions


# --- What the judge sees ---


def test_the_verdict_puts_the_reason_before_the_verdict():
    assert list(PairwiseVerdict.model_fields) == ["reason", "verdict"]


def test_the_judge_sees_only_the_message_and_the_two_replies(priced_model_ref):
    fake = FakeJudge()

    compare(judge(fake, priced_model_ref), "How am I doing?", "Up 4%.", "Up 4%, nice.")

    for _, prompt in fake.calls:
        assert "How am I doing?" in prompt
        assert "Up 4%." in prompt and "Up 4%, nice." in prompt
        for label in ("reply_a", "reply_b", "haiku", "sonnet", "prompt"):
            assert label not in prompt.lower()


def test_each_pair_is_judged_once_in_each_order(priced_model_ref):
    fake = FakeJudge()

    compare(judge(fake, priced_model_ref), "Hi", "first", "second")

    shown = [
        re.search(r"<reply_1>\n(.*?)\n</reply_1>", prompt, re.DOTALL).group(1)
        for _, prompt in fake.calls
    ]
    assert shown == ["first", "second"]


# --- Resolving the two orders ---


@pytest.mark.parametrize(
    "a_first, b_first, outcome, flipped",
    [
        ("reply_1", "reply_2", "a", False),  # A preferred in both orders
        ("reply_2", "reply_1", "b", False),  # B preferred in both orders
        ("tie", "tie", "tie", False),
        ("reply_1", "reply_1", "tie", True),  # the first-shown reply wins either way
        ("reply_2", "reply_2", "tie", True),  # the second-shown reply wins either way
        ("reply_1", "tie", "tie", True),  # a win in one order only is not a win
        ("tie", "reply_1", "tie", True),
    ],
)
def test_a_win_counts_only_when_both_orders_agree(a_first, b_first, outcome, flipped):
    assert resolve(a_first, b_first) == (outcome, flipped)


def test_a_judge_without_position_bias_picks_the_better_reply_wherever_it_is(priced_model_ref):
    j = judge(FakeJudge(decide=prefers("plain")), priced_model_ref)

    assert compare(j, "Hi", "plain", "hyped").outcome == "a"
    assert compare(j, "Hi", "hyped", "plain").outcome == "b"


def test_a_judge_that_always_picks_the_first_reply_yields_a_flipped_tie(priced_model_ref):
    verdict = compare(judge(FakeJudge(decide=always("reply_1")), priced_model_ref), "Hi", "x", "y")

    assert verdict.outcome == "tie"
    assert verdict.flipped
    assert verdict.a_first.verdict == "reply_1" and verdict.b_first.verdict == "reply_1"
    assert verdict.a_first.reason == "judged reply_1"


# --- Cost ---


def test_both_calls_are_priced_and_charged_to_the_guard(priced_model_ref):
    usage = RequestUsage(input_tokens=2000, output_tokens=80)
    guard = CostGuard(Decimal("1"))

    verdict = compare(judge(FakeJudge(usage=usage), priced_model_ref, guard), "Hi", "x", "y")

    one_call = cost_usd(Usage(input_tokens=2000, output_tokens=80), priced_model_ref.pricing)
    assert verdict.cost_usd == 2 * one_call
    assert guard.spent == 2 * one_call


def test_no_call_starts_once_the_ceiling_is_reached(priced_model_ref):
    fake = FakeJudge()
    guard = CostGuard(Decimal("0.000001"))
    guard.add(Decimal("0.000001"))

    with pytest.raises(CeilingReached):
        compare(judge(fake, priced_model_ref, guard), "Hi", "x", "y")
    assert fake.calls == []


def test_the_estimate_prices_both_orders_at_the_real_lengths(priced_model_ref):
    short = estimate_compare_cost(RUBRIC, PREAMBLE, "Hi", "x", "y", model_ref=priced_model_ref)
    long = estimate_compare_cost(
        RUBRIC, PREAMBLE, "Hi", "x" * 4000, "y", model_ref=priced_model_ref
    )

    assert short > 0
    assert long > short


def test_the_estimate_prices_each_call_s_output_at_its_cap(priced_model_ref):
    # A call can't write more than its max_tokens, so pricing output at the cap can't come in
    # under. Pricing it at an expected length did: real comparisons cost about 1.5 times that.
    estimate = estimate_compare_cost(RUBRIC, PREAMBLE, "Hi", "x", "y", model_ref=priced_model_ref)

    output_cap = cost_usd(Usage(output_tokens=MAX_OUTPUT_TOKENS), priced_model_ref.pricing)
    assert estimate >= 2 * output_cap


def test_the_estimate_adds_the_uncounted_input_to_each_call(priced_model_ref):
    reply = "x" * 4000
    estimate = estimate_compare_cost(
        RUBRIC, PREAMBLE, "Hi", reply, reply, model_ref=priced_model_ref
    )
    without_replies = estimate_compare_cost(
        RUBRIC, PREAMBLE, "Hi", "", "", model_ref=priced_model_ref
    )

    replies_input = cost_usd(
        Usage(input_tokens=2 * len(reply) // CHARS_PER_TOKEN), priced_model_ref.pricing
    )
    assert estimate - without_replies == 2 * replies_input
    overhead = cost_usd(Usage(input_tokens=EXTRA_INPUT_TOKENS_PER_CALL), priced_model_ref.pricing)
    assert without_replies >= 2 * (
        overhead + cost_usd(Usage(output_tokens=MAX_OUTPUT_TOKENS), priced_model_ref.pricing)
    )
