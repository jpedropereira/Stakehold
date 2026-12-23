"""Pedro, the portfolio reviewer: his prompt, his tools and his model policy.

Who he is and why his prompt says what it does: docs/persona.md. His tools and loop budgets:
docs/tools-and-loop.md.
"""

from agent.models.types import Sampling
from agent.personas.prompt import load_prompt
from agent.personas.spec import AgentSpec, LoopPolicy, ModelPolicy

PEDRO_PROMPT_VERSION = 4

# Sampling stays at its defaults. The Anthropic adapter never sends `temperature`: these models
# refuse non-default values (docs/providers.md). An unset output limit falls back to the catalogue
# entry's `default_max_output_tokens`, which is set to the loop's output budget.
_SAMPLING = Sampling()


def pedro_spec() -> AgentSpec:
    # One load gives both the text and the hash, so they can't come from different files.
    prompt = load_prompt("pedro", PEDRO_PROMPT_VERSION)
    return AgentSpec(
        name="pedro",
        # Holdings answer most questions, so the runner loads them first. They're not offered too
        # (docs/tools-and-loop.md, "Holdings are preloaded, not chosen").
        preloaded_tools=("get_holdings",),
        offered_tools=("get_performance", "get_risk", "get_concentration", "get_backtest"),
        # PD-4's defaults, to be tuned against the first eval baseline (PD-17).
        loop_policy=LoopPolicy(),
        # Haiku remains the default. A user's saved choice can select another permitted model.
        model_policy=ModelPolicy(
            models=(
                "anthropic:claude-haiku-5-5",
                "anthropic:claude-sonnet-5-5",
                "anthropic:claude-opus-5-5",
                "openai:gpt-6-luna",
                "openai:gpt-6.1-terra",
                "openai:gpt-6.2-sol",
            ),
            sampling=_SAMPLING,
        ),
        system_prompt=prompt.text,
        prompt_hash=prompt.sha256,
        uses_reply_language=True,
    )
