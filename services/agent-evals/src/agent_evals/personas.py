"""The personas the CLI can evaluate, by name.

Each entry builds the `AgentSpec` that `agent` itself runs, so an eval measures the prompt, tools
and loop policy that ship.
"""

from collections.abc import Callable, Mapping

from agent.personas.pedro import pedro_spec
from agent.personas.spec import AgentSpec

PERSONAS: Mapping[str, Callable[[], AgentSpec]] = {"pedro": pedro_spec}
