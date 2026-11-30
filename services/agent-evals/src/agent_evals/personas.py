"""The personas the CLI can evaluate, by name.

Each entry builds the `AgentSpec` that `agent` itself runs, so an eval measures the prompt, tools
and loop policy that ship. Empty until Pedro's spec exists in `agent` (PD-15): that change adds
`"pedro"` here, built from `agent`'s public API.
"""

from collections.abc import Callable, Mapping

from agent.personas.spec import AgentSpec

PERSONAS: Mapping[str, Callable[[], AgentSpec]] = {}
