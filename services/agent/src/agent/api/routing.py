"""Which model a run may use, given the user's consent (docs/architecture.md, "Consent and model
routing").

Filter the persona's models by consent and pick the preference if eligible, or the first
eligible model otherwise. The caller reports an empty result as a typed refusal.
"""

from collections.abc import Sequence

from agent.consent.domain import Policy
from agent.models.catalogue import Catalogue, CatalogueEntry, Residency

_PERMITTED: dict[Policy, frozenset[Residency]] = {
    Policy.OFF: frozenset(),
    Policy.LOCAL_ONLY: frozenset({Residency.LOCAL}),
    Policy.CLOUD_ALLOWED: frozenset({Residency.LOCAL, Residency.CLOUD}),
}


def select_model(
    models: Sequence[str],
    catalogue: Catalogue,
    policy: Policy,
    *,
    preferred_model_id: str | None = None,
) -> CatalogueEntry | None:
    """The preferred permitted model, then the first permitted model. A persona with no list runs
    the catalogue's default. Raises `UnknownModel` for a listed id the catalogue lacks: that's a
    configuration error, not something to route around."""
    entries = [catalogue.get(m) for m in models] if models else [catalogue.default]
    permitted = _PERMITTED[Policy(policy)]
    eligible = [entry for entry in entries if entry.residency in permitted]
    return next(
        (entry for entry in eligible if entry.id == preferred_model_id),
        eligible[0] if eligible else None,
    )
