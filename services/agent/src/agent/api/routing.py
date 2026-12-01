"""Which model a run may use, given the user's consent (docs/architecture.md, "Consent and model
routing").

The persona's model list is filtered by the policy against each catalogue entry's residency, and
the first that remains runs. Nothing remaining is a refusal the caller reports with a typed event,
never a silent switch to a model the user didn't allow.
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
    models: Sequence[str], catalogue: Catalogue, policy: Policy
) -> CatalogueEntry | None:
    """The first of `models` that `policy` permits, or None. A persona that lists no model runs
    the catalogue's default. Raises `UnknownModel` for a listed id the catalogue lacks: that's a
    configuration error, not something to route around."""
    entries = [catalogue.get(m) for m in models] if models else [catalogue.default]
    permitted = _PERMITTED[Policy(policy)]
    return next((entry for entry in entries if entry.residency in permitted), None)
