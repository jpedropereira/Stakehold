"""Consent decides which of a persona's models a run may use (docs/architecture.md, "Consent and
model routing")."""

import copy
from datetime import UTC, datetime
from uuid import UUID

import pytest
import yaml
from agent.api.routing import pedro_default, select_model
from agent.consent.domain import ConsentChange, Policy
from agent.models.catalogue import DEFAULT_CATALOGUE_PATH, UnknownModel, parse_catalogue

SONNET = "anthropic:claude-sonnet-5-5"
HAIKU = "anthropic:claude-haiku-5-5"
LUNA = "openai:gpt-6-luna"
LOCAL = "local:test-model"


@pytest.fixture(scope="module")
def shipped_data():
    return yaml.safe_load(DEFAULT_CATALOGUE_PATH.read_text())


@pytest.fixture
def catalogue(shipped_data):
    """The shipped catalogue plus one local model."""
    data = copy.deepcopy(shipped_data)
    local = copy.deepcopy(data["models"][0])
    local.update(id=LOCAL, model_name="test-model", residency="local")
    data["models"].append(local)
    return parse_catalogue(data)


@pytest.fixture
def shipped(shipped_data):
    return parse_catalogue(shipped_data)


def test_off_permits_no_model(catalogue):
    assert select_model((SONNET, LOCAL), catalogue, Policy.OFF) is None


def test_cloud_allowed_runs_the_first_listed_model(catalogue):
    assert select_model((HAIKU, SONNET), catalogue, Policy.CLOUD_ALLOWED).id == HAIKU


def test_cloud_allowed_also_permits_a_local_model(catalogue):
    assert select_model((LOCAL, SONNET), catalogue, Policy.CLOUD_ALLOWED).id == LOCAL


def test_local_only_skips_cloud_models_for_the_first_local_one(catalogue):
    assert select_model((SONNET, LOCAL), catalogue, Policy.LOCAL_ONLY).id == LOCAL


def test_local_only_with_no_local_model_listed_permits_nothing(shipped):
    assert select_model((SONNET, HAIKU), shipped, Policy.LOCAL_ONLY) is None


def test_local_only_never_falls_back_to_a_local_model_the_persona_doesnt_list(catalogue):
    assert select_model((SONNET,), catalogue, Policy.LOCAL_ONLY) is None


def test_a_persona_that_lists_no_model_runs_the_catalogue_default(shipped):
    assert select_model((), shipped, Policy.CLOUD_ALLOWED).id == HAIKU


def test_a_listed_model_missing_from_the_catalogue_is_a_configuration_error(shipped):
    with pytest.raises(UnknownModel):
        select_model(("anthropic:gone", HAIKU), shipped, Policy.CLOUD_ALLOWED)


def test_preference_wins_over_the_default(shipped):
    assert (
        select_model((HAIKU, SONNET), shipped, Policy.CLOUD_ALLOWED, preferred_model_id=SONNET).id
        == SONNET
    )


@pytest.mark.parametrize("preferred", [SONNET, "anthropic:retired"])
def test_preference_outside_the_policy_falls_back_to_first_permitted(catalogue, preferred):
    assert (
        select_model(
            (HAIKU, LOCAL), catalogue, Policy.CLOUD_ALLOWED, preferred_model_id=preferred
        ).id
        == HAIKU
    )


@pytest.mark.parametrize(("policy", "expected"), [(Policy.OFF, None), (Policy.LOCAL_ONLY, LOCAL)])
def test_preference_cannot_override_consent(catalogue, policy, expected):
    entry = select_model((SONNET, LOCAL), catalogue, policy, preferred_model_id=SONNET)
    assert (entry.id if entry else None) == expected


@pytest.mark.parametrize(
    ("policy", "version", "unavailable", "expected"),
    [
        (None, None, (), HAIKU),
        (Policy.OFF, "consent-v2", (), HAIKU),
        (Policy.LOCAL_ONLY, "consent-v2", (), HAIKU),
        (Policy.CLOUD_ALLOWED, "consent-v1", (), HAIKU),
        (Policy.CLOUD_ALLOWED, "unknown", (), HAIKU),
        (Policy.CLOUD_ALLOWED, "consent-v2", (LUNA,), HAIKU),
        (Policy.CLOUD_ALLOWED, "consent-v2", (), LUNA),
    ],
)
def test_pedro_default_requires_current_cloud_consent_and_available_luna(
    policy, version, unavailable, expected
):
    consent = None
    if policy is not None:
        consent = ConsentChange(1, UUID(int=1), policy, version, datetime(2026, 1, 1, tzinfo=UTC))
    assert pedro_default((HAIKU, LUNA), consent, frozenset(unavailable)) == expected
    assert pedro_default((HAIKU, SONNET), consent, frozenset()) == HAIKU
