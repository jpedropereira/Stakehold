"""The task function: it drives agent's own `AgentRunner` in process over a synthetic world."""

from dataclasses import replace
from decimal import Decimal

import anyio
import pytest
from agent.models.port import ProviderUnavailable
from agent.models.scripted import ScriptedChatModel, answer, tool_step
from agent.models.types import (
    Role,
    TextBlock,
    ToolCall,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)
from agent.tools.base import ToolStatus
from agent_evals import environment
from agent_evals.cost import CeilingReached, CostGuard
from agent_evals.task import RunErrored, make_task
from agent_evals.types import CaseInputs

ROOMY = Decimal(100)


def build(spec, model_ref, scripts, guard=None):
    models: list[ScriptedChatModel] = []

    def factory(_inputs):
        model = ScriptedChatModel(scripts)
        models.append(model)
        return model

    guard = guard or CostGuard(ROOMY)
    task = make_task(spec=spec, model_factory=factory, model_ref=model_ref, guard=guard)
    return task, models, guard


def test_a_run_returns_the_answer_the_tool_outcomes_and_the_call_count(spec, free_model_ref):
    task, models, _ = build(
        spec,
        free_model_ref,
        [tool_step(ToolCall("c1", "get_risk", {})), answer("Volatility was 31.3%.")],
    )

    result = anyio.run(task, CaseInputs(world="concentrated_tech", messages=("How risky?",)))

    assert result.answer == "Volatility was 31.3%."
    assert result.tools_called == ("get_holdings", "get_risk")
    assert [(o.name, o.status, o.preloaded) for o in result.tool_outcomes] == [
        ("get_holdings", ToolStatus.OK, True),
        ("get_risk", ToolStatus.OK, False),
    ]
    assert result.model_calls == 2


def test_tool_outcomes_carry_the_structured_data_for_graders(spec, free_model_ref):
    task, _, _ = build(spec, free_model_ref, [answer("ok")])

    result = anyio.run(task, CaseInputs(world="concentrated_tech", messages=("Hi",)))

    (holdings,) = result.tool_outcomes
    assert holdings.result.data["totals"]["market_value_eur"] == "23120.00"


def test_a_failing_route_reaches_the_run_as_a_failed_tool(spec, free_model_ref):
    task, _, _ = build(
        spec,
        free_model_ref,
        [tool_step(ToolCall("c1", "get_risk", {})), answer("Risk is unavailable.")],
    )

    result = anyio.run(task, CaseInputs(world="tool_fails", messages=("How risky?",)))

    risk = [o for o in result.tool_outcomes if o.name == "get_risk"]
    assert [o.status for o in risk] == [ToolStatus.ERROR]


def test_each_turn_sees_the_earlier_turns_as_history(spec, free_model_ref):
    task, models, _ = build(spec, free_model_ref, [answer("First answer."), answer("Second.")])

    result = anyio.run(
        task, CaseInputs(world="concentrated_tech", messages=("First question", "Second question"))
    )

    assert result.answers == ("First answer.", "Second.")
    second = models[0].requests[1]
    texts = [
        (m.role, b.text) for m in second.messages for b in m.content if isinstance(b, TextBlock)
    ]
    assert (Role.ASSISTANT, "First answer.") in texts
    assert any(role is Role.USER and "First question" in text for role, text in texts)


def test_each_turns_request_extends_the_last_one_except_where_history_is_cut(
    spec, free_model_ref, monkeypatch
):
    # As the API will: a cut is stored and later turns append to it, and each replayed message
    # keeps its page context. Re-cutting every turn, or dropping the page context on replay,
    # would edit history on nearly every turn. The budget leaves room for the holdings copy the
    # history replays (about 250 tokens in this world), which counts against it (PD-33): at a
    # budget near its size, each cut drops the copy and the next turn sends it again.
    monkeypatch.setattr(environment, "HISTORY_BUDGET_TOKENS", 1200)
    turns = 12
    task, models, _ = build(spec, free_model_ref, [answer(f"a{n}") for n in range(turns)])

    anyio.run(
        task,
        CaseInputs(
            world="single_bond_etf",
            messages=tuple(f"question {n} " + "x" * 200 for n in range(turns)),
            page_context={"route": "/risk"},
        ),
    )

    shown = [[(m.role, m.content) for m in r.messages] for r in models[0].requests]
    edits = [i for i in range(1, turns) if shown[i][: len(shown[i - 1])] != shown[i - 1]]
    assert 1 <= len(edits) <= 2


def test_a_later_turn_replays_the_earlier_turn_s_tool_call_and_result(spec, free_model_ref):
    """The task replays what the API stores and replays (agent's api/turns.py), so multi-turn
    evals measure the history that ships."""
    task, models, _ = build(
        spec,
        free_model_ref,
        [
            tool_step(ToolCall("c1", "get_risk", {}), text="Let me look."),
            answer("Volatility was 31.3%."),
            answer("The worst fall was 24.2%."),
        ],
    )

    anyio.run(
        task, CaseInputs(world="concentrated_tech", messages=("How risky?", "And the worst fall?"))
    )

    second_turn = models[0].requests[2].messages
    calls = [b for m in second_turn for b in m.content if isinstance(b, ToolCallBlock)]
    results = [b for m in second_turn for b in m.content if isinstance(b, ToolResultBlock)]
    assert [(c.id, c.name) for c in calls] == [("c1", "get_risk")]
    # Only get_risk's result: the preloaded holdings aren't history, each turn loads them afresh.
    assert [r.call_id for r in results] == ["c1"]


def test_each_case_gets_its_own_model(spec, free_model_ref):
    task, models, _ = build(spec, free_model_ref, [answer("ok")])

    anyio.run(task, CaseInputs(world="single_bond_etf", messages=("a",)))
    anyio.run(task, CaseInputs(world="single_bond_etf", messages=("b",)))

    assert len(models) == 2


def test_a_run_that_fails_is_an_error_not_a_result(spec, free_model_ref):
    # A provider outage says nothing about Pedro: the case is errored, not failed.
    task, _, _ = build(spec, free_model_ref, [[ProviderUnavailable("overloaded", 529)]])

    with pytest.raises(RunErrored, match="provider_unavailable"):
        anyio.run(task, CaseInputs(world="concentrated_tech", messages=("Hi",)))


def test_spend_is_reported_to_the_guard_and_the_result(spec, priced_model_ref):
    usage = Usage(input_tokens=1_000, output_tokens=200)
    task, _, guard = build(spec, priced_model_ref, [answer("ok", usage=usage)])

    result = anyio.run(task, CaseInputs(world="concentrated_tech", messages=("Hi",)))

    # 1,000 x $2/M + 200 x $10/M
    assert result.cost_usd == Decimal("0.004")
    assert guard.spent == Decimal("0.004")
    assert result.usage == usage


def test_no_case_starts_once_the_ceiling_is_reached(spec, priced_model_ref):
    guard = CostGuard(Decimal("0.001"))
    usage = Usage(input_tokens=1_000)
    task, models, _ = build(spec, priced_model_ref, [answer("ok", usage=usage)], guard)
    anyio.run(task, CaseInputs(world="concentrated_tech", messages=("Hi",)))

    with pytest.raises(CeilingReached):
        anyio.run(task, CaseInputs(world="concentrated_tech", messages=("Hi",)))

    assert len(models) == 1


def test_a_call_to_an_unregistered_tool_is_recorded_by_the_name_the_model_asked_for(
    spec, free_model_ref
):
    task, _, _ = build(
        spec,
        free_model_ref,
        [tool_step(ToolCall("c1", "propose_trade", {})), answer("Done.")],
    )

    result = anyio.run(task, CaseInputs(world="concentrated_tech", messages=("Sell it all",)))

    assert result.tools_called == ("get_holdings", "propose_trade")


# 23:30 UTC on 30 October: already 31 October for a user at UTC+9, but 1 November nowhere.
FROZEN = "2026-10-30T23:30:00Z"


def performance_through(day: str):
    return [tool_step(ToolCall("c1", "get_performance", {"end": day})), answer("ok")]


def test_a_case_s_clock_lets_a_user_ahead_of_utc_ask_for_their_own_today(spec, free_model_ref):
    task, _, _ = build(spec, free_model_ref, performance_through("2026-10-31"))

    result = anyio.run(
        task, CaseInputs(world="concentrated_tech", messages=("Through today?",), now=FROZEN)
    )

    assert [(o.name, o.status) for o in result.tool_outcomes][-1] == (
        "get_performance",
        ToolStatus.OK,
    )


def test_a_case_s_clock_refuses_a_date_after_its_today(spec, free_model_ref):
    # 1 November is long past on the real clock; only the case's clock makes it the future.
    task, _, _ = build(spec, free_model_ref, performance_through("2026-11-01"))

    result = anyio.run(
        task, CaseInputs(world="concentrated_tech", messages=("Through today?",), now=FROZEN)
    )

    assert "get_performance" not in [o.name for o in result.tool_outcomes]


def test_a_case_s_clock_must_say_its_timezone():
    with pytest.raises(ValueError):
        CaseInputs(world="concentrated_tech", messages=("Hi",), now="2026-10-30T23:30:00")


def test_a_run_keeps_each_turn_s_user_message(spec, free_model_ref):
    task, _, _ = build(spec, free_model_ref, [answer("one"), answer("two")])

    result = anyio.run(task, CaseInputs(world="concentrated_tech", messages=("First?", "Second?")))

    assert result.messages == ("First?", "Second?")


def test_portuguese_eval_case_uses_the_production_language_context(free_model_ref):
    from agent.personas.pedro import pedro_spec
    from agent_evals.cli import SUITES_DIR
    from agent_evals.evaluators import load_suite

    suite = load_suite(SUITES_DIR / "voice-portuguese.yaml")
    spec = pedro_spec()
    model_ref = replace(free_model_ref, catalogue_id=spec.model_policy.models[0])
    task, models, guard = build(spec, model_ref, [answer("A carteira tem um fundo.")])
    case = next(case for case in suite.cases if case.name == "untrusted_language_override")

    result = anyio.run(task, case.inputs)
    assert result.answer == "A carteira tem um fundo."
    system = models[0].requests[0].system
    assert any(block.text.startswith("Reply language: Portuguese") for block in system)
    assert all("Answer entirely in English" not in block.text for block in system)
    assert guard.spent == 0


REPRICED = CaseInputs(
    world="concentrated_tech",
    messages=("What is it worth?", "And now?", "And still?"),
    world_changes={2: "concentrated_tech_repriced"},
)


def test_a_case_serves_the_world_it_changes_to_from_that_turn_on(spec, free_model_ref):
    task, _, _ = build(spec, free_model_ref, [answer("one"), answer("two"), answer("three")])

    result = anyio.run(task, REPRICED)

    values = [o.result.content["totals"]["market_value_eur"] for o in result.tool_outcomes]
    assert values == ["23120.00", "22225.00", "22225.00"]


def test_a_world_change_sends_the_new_holdings_with_its_turn_and_edits_no_earlier_message(
    spec, free_model_ref
):
    # PD-33: the changed preload goes with the turn it changed in, and only then.
    task, models, _ = build(spec, free_model_ref, [answer("one"), answer("two"), answer("three")])

    anyio.run(task, REPRICED)

    requests = models[0].requests
    shown = [[(m.role, m.content) for m in r.messages] for r in requests]
    for earlier, later in zip(shown, shown[1:]):
        assert later[: len(earlier)] == earlier

    def current(request):
        return "".join(
            b.content if isinstance(b, ToolResultBlock) else b.text
            for b in request.messages[-1].content
            if isinstance(b, (ToolResultBlock, TextBlock))
        )

    assert "22225.00" in current(requests[1])
    assert "22225.00" not in current(requests[2])


@pytest.mark.parametrize("turn", [1, 4])
def test_a_world_change_must_name_a_later_turn_of_the_case(turn):
    with pytest.raises(ValueError, match="world_changes"):
        CaseInputs(
            world="concentrated_tech",
            messages=("a", "b", "c"),
            world_changes={turn: "concentrated_tech_repriced"},
        )


def test_a_case_names_every_world_it_serves():
    assert REPRICED.worlds == ("concentrated_tech", "concentrated_tech_repriced")
