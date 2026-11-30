"""What the runner needs to know about the model it was given, for budgets, logs and spans."""

from dataclasses import dataclass

from agent.models.pricing import Pricing


@dataclass(frozen=True)
class ModelRef:
    """A resolved catalogue entry. PD-13's catalogue builds these; the runner never branches on
    `provider`, it only reports it."""

    catalogue_id: str
    provider: str
    model_name: str
    pricing: Pricing
