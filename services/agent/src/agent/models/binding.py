"""What the runner needs to know about the model it was given, for budgets, logs and spans."""

from dataclasses import dataclass

from agent.models.adapters import ADAPTERS
from agent.models.pricing import Pricing, estimate_input_tokens
from agent.models.types import ModelRequest


@dataclass(frozen=True)
class ModelRef:
    """A resolved catalogue entry. PD-13's catalogue builds these; the runner never branches on
    `provider`, it only reports it."""

    catalogue_id: str
    provider: str
    model_name: str
    pricing: Pricing
    adapter: str | None = None

    def estimate_input_tokens(self, request: ModelRequest) -> int:
        """Estimate the selected adapter's input, even when no provider client exists."""
        if self.adapter is None:
            return estimate_input_tokens(request)
        return ADAPTERS[self.adapter].estimate_input_tokens(request, self.model_name)
