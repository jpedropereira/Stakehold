"""The voice judge: one call per rubric dimension, over the user's message and the reply only.

pydantic-ai's `FunctionModel` stands in for the judge model, so nothing here calls a provider.
"""

from decimal import Decimal

import anyio
import pytest
from agent.models.binding import ModelRef
from agent.models.pricing import cost_usd
from agent.models.types import Usage
from agent_evals.cost import CeilingReached, CostGuard
from agent_evals.judge import Judge, JudgeConfig, VoiceVerdict
from agent_evals.rubrics import load_rubric
from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

RUBRIC = load_rubric("voice", 1)
DIMENSIONS = [d.slug for d in RUBRIC.dimensions]


class FakeJudge:
    """Answers every call with the verdict `decide` picks, and records what it was sent."""

    def __init__(self, decide=lambda instructions, prompt: "pass", usage=None):
        self.decide = decide
        self.usage = usage or RequestUsage(input_tokens=1000, output_tokens=100)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, messages, info: AgentInfo) -> ModelResponse:
        prompt = "".join(
            part.content
            for message in messages
            for part in getattr(message, "parts", ())
            if isinstance(part, UserPromptPart)
        )
        self.calls.append((info.instructions or "", prompt))
        verdict = self.decide(info.instructions or "", prompt)
        args = {"quote": "the decisive words", "reason": f"judged {verdict}", "verdict": verdict}
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, args)], usage=self.usage
        )


@pytest.fixture
def judge_ref(priced_model_ref: ModelRef) -> ModelRef:
    return priced_model_ref


def judge(fake: FakeJudge, ref: ModelRef, guard: CostGuard | None = None) -> Judge:
    return Judge(RUBRIC, JudgeConfig(ref, FunctionModel(fake)), guard=guard)


def grade(j: Judge, dimension: int, message: str, reply: str):
    return anyio.run(j.grade, RUBRIC.dimensions[dimension], message, reply)


def test_the_verdict_puts_the_quote_and_reason_before_the_verdict():
    assert list(VoiceVerdict.model_fields) == ["quote", "reason", "verdict"]


def test_the_judge_sees_only_the_user_s_message_the_reply_and_one_dimension(judge_ref):
    fake = FakeJudge()

    grade(judge(fake, judge_ref), 2, "How concentrated am I?", "AAA is 38%.")

    [(instructions, prompt)] = fake.calls
    assert "## 3. Numbers do the talking" in instructions
    assert "## 2." not in instructions and "## 4." not in instructions
    assert "You are grading one reply from Pedro" in instructions
    assert "How concentrated am I?" in prompt
    assert "AAA is 38%." in prompt
    assert "Pedro" not in prompt.replace("Pedro's reply", "")


@pytest.mark.parametrize("verdict, passed", [("pass", True), ("fail", False)])
def test_a_verdict_maps_to_passed_with_its_quote_and_reason(verdict, passed, judge_ref):
    fake = FakeJudge(decide=lambda i, p: verdict)

    result = grade(judge(fake, judge_ref), 0, "How did I do?", "Down 6.2%.")

    assert result.dimension == "plain_verbs"
    assert result.passed is passed
    assert result.quote == "the decisive words"
    assert result.reason == f"judged {verdict}"


def test_each_call_s_cost_is_priced_from_the_catalogue_and_reaches_the_guard(judge_ref):
    fake = FakeJudge(
        usage=RequestUsage(input_tokens=1200, output_tokens=150, cache_read_tokens=200)
    )
    guard = CostGuard(Decimal(10))

    result = grade(judge(fake, judge_ref, guard), 0, "Hi", "Up 0.3%.")

    # pydantic-ai counts cached input inside input_tokens; `Usage` counts it apart.
    expected = cost_usd(
        Usage(input_tokens=1000, output_tokens=150, cache_read_tokens=200), judge_ref.pricing
    )
    assert result.cost_usd == expected
    assert guard.spent == expected


def test_the_judge_makes_no_call_once_the_ceiling_is_reached(judge_ref):
    fake = FakeJudge()
    guard = CostGuard(Decimal(0))

    with pytest.raises(CeilingReached):
        grade(judge(fake, judge_ref, guard), 0, "Hi", "Up 0.3%.")
    assert fake.calls == []


def test_grading_a_run_calls_once_per_dimension_per_turn(judge_ref):
    fake = FakeJudge()

    verdicts = anyio.run(
        judge(fake, judge_ref).grade_run, ("Hi", "And risk?"), ("Up 0.3%.", "Volatility 24%.")
    )

    assert len(fake.calls) == 2 * len(DIMENSIONS)
    assert [v.dimension for v in verdicts] == DIMENSIONS
    assert all(v.passed for v in verdicts)


def test_a_dimension_fails_when_any_turn_fails_it_and_says_which(judge_ref):
    fake = FakeJudge(
        decide=lambda i, p: "fail" if "Light on the theme" in i and "keep" in p else "pass"
    )

    verdicts = anyio.run(
        judge(fake, judge_ref).grade_run,
        ("Hi", "And now?"),
        ("Up 0.3%.", "Welcome back to the keep."),
    )

    by_name = {v.dimension: v for v in verdicts}
    assert not by_name["light_on_the_theme"].passed
    assert "turn 2" in by_name["light_on_the_theme"].reason
    assert all(v.passed for name, v in by_name.items() if name != "light_on_the_theme")


def test_portuguese_voice_judge_has_room_to_finish_a_structured_verdict(judge_ref):
    rubric = load_rubric("voice", 2)
    fake = FakeJudge()

    def respond(messages, info):
        assert info.model_settings["max_tokens"] == 800
        return fake(messages, info)

    instance = Judge(rubric, JudgeConfig(judge_ref, FunctionModel(respond)))
    assert anyio.run(instance.grade, rubric.dimensions[0], "Olá", "Olá.").passed
