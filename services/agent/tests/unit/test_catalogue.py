"""The model catalogue: the shipped file, and the configs the loader refuses
(docs/providers.md)."""

import copy
from decimal import Decimal

import pytest
import yaml
from agent.models.catalogue import (
    DEFAULT_CATALOGUE_PATH,
    CatalogueError,
    Residency,
    UnknownModel,
    load_catalogue,
    parse_catalogue,
)
from agent.models.pricing import LongContextTier, Pricing, cost_usd
from agent.models.types import Usage

SONNET = "anthropic:claude-sonnet-5-5"
HAIKU = "anthropic:claude-haiku-5-5"
OPUS = "anthropic:claude-opus-5-5"
LUNA = "openai:gpt-6-luna"
TERRA = "openai:gpt-6.1-terra"
SOL = "openai:gpt-6.2-sol"


@pytest.fixture(scope="module")
def shipped():
    return load_catalogue(DEFAULT_CATALOGUE_PATH)


def test_the_shipped_catalogue_lists_the_six_models(shipped):
    assert set(shipped.ids) == {SONNET, HAIKU, OPUS, LUNA, TERRA, SOL}


def test_the_default_model_is_haiku(shipped):
    assert shipped.default.id == HAIKU


@pytest.mark.parametrize("model_id", [SONNET, HAIKU, OPUS])
def test_every_shipped_model_is_an_anthropic_cloud_model(shipped, model_id):
    entry = shipped.get(model_id)

    assert entry.adapter == "anthropic"
    assert entry.provider == "anthropic"
    assert entry.model_name == model_id.removeprefix("anthropic:")
    assert entry.residency is Residency.CLOUD


@pytest.mark.parametrize("model_id", [SONNET, HAIKU, OPUS])
def test_every_shipped_model_has_a_1m_context_and_128k_output(shipped, model_id):
    caps = shipped.get(model_id).capabilities

    assert caps.context_window == 1_000_000
    assert caps.max_output_tokens == 128_000
    assert caps.tool_calling and caps.parallel_tool_calls and caps.streaming
    assert caps.prompt_caching and caps.reasoning


# USD per million tokens from Anthropic's pricing page, read on 2026-11-30. Hard-coded on purpose:
# a change to the file's prices should be a deliberate edit here too.
@pytest.mark.parametrize(
    ("model_id", "rates"),
    [
        (SONNET, ("2", "10", "0.10", "2.50", "4")),
        (OPUS, ("4", "20", "0.20", "5", "8")),
        (HAIKU, ("0.10", "0.50", "0.01", "0.125", "0.20")),
    ],
)
def test_shipped_prices_match_anthropics_pricing_page(shipped, model_id, rates):
    pricing = shipped.get(model_id).pricing

    assert (
        pricing.input,
        pricing.output,
        pricing.cache_read,
        pricing.cache_write_5m,
        pricing.cache_write_1h,
    ) == tuple(Decimal(r) for r in rates)
    assert pricing.residency_multiplier == 1


def test_haiku_is_priced_higher_above_a_100k_token_prompt(shipped):
    assert shipped.get(HAIKU).pricing.long_context == LongContextTier(
        above_input_tokens=100_000,
        input=Decimal("0.50"),
        output=Decimal("2.50"),
        cache_read=Decimal("0.05"),
        cache_write_5m=Decimal("0.625"),
        cache_write_1h=Decimal("1"),
    )


@pytest.mark.parametrize("model_id", [SONNET, OPUS])
def test_sonnet_and_opus_have_no_long_context_tier(shipped, model_id):
    assert shipped.get(model_id).pricing.long_context is None


def test_every_price_carries_the_catalogues_pricing_version(shipped):
    assert shipped.pricing_version
    assert {shipped.get(i).pricing.pricing_version for i in shipped.ids} == {
        shipped.pricing_version
    }


def test_shipped_models_cap_a_calls_output_at_the_turn_budget(shipped):
    for model_id in shipped.ids:
        assert shipped.get(model_id).default_max_output_tokens == 8_000


def test_model_ref_is_what_the_runner_reports_against(shipped):
    ref = shipped.get(SONNET).model_ref

    assert ref.catalogue_id == SONNET
    assert ref.provider == "anthropic"
    assert ref.model_name == "claude-sonnet-5-5"
    assert isinstance(ref.pricing, Pricing)
    assert ref.pricing.pricing_version == shipped.pricing_version


def test_an_unknown_model_id_is_refused(shipped):
    with pytest.raises(UnknownModel):
        shipped.get("anthropic:claude-made-up")


# -- configs the loader refuses -----------------------------------------------------------------


def _entry(model_id="anthropic:m", **overrides):
    entry = {
        "id": model_id,
        "adapter": "anthropic",
        "provider": "anthropic",
        "model_name": model_id.split(":", 1)[1],
        "residency": "cloud",
        "capabilities": {
            "tool_calling": True,
            "parallel_tool_calls": True,
            "streaming": True,
            "context_window": 200_000,
            "max_output_tokens": 8_000,
            "prompt_caching": True,
            "reasoning": False,
        },
        "pricing": {
            "input": "1",
            "output": "5",
            "cache_read": "0.1",
            "cache_write_5m": "1.25",
            "cache_write_1h": "2",
        },
    }
    entry.update(overrides)
    return entry


def _config(**overrides):
    config = {"pricing_version": "test-1", "default": "anthropic:m", "models": [_entry()]}
    config.update(overrides)
    return config


def _with(path, value):
    """The valid config with the value at `path` (keys and list indexes) replaced."""
    config = _config()
    target = config
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return config


def _without(path):
    config = _config()
    target = config
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    return config


def test_a_minimal_config_parses():
    catalogue = parse_catalogue(_config())

    assert catalogue.default.id == "anthropic:m"
    assert catalogue.default.default_max_output_tokens is None
    assert catalogue.default.options.effort is None


def test_a_long_context_tier_parses():
    tier = {
        "above_input_tokens": 100,
        "input": "2",
        "output": "10",
        "cache_read": "0.2",
        "cache_write_5m": "2.5",
        "cache_write_1h": "4",
    }
    catalogue = parse_catalogue(_with(["models", 0, "pricing", "long_context"], tier))

    assert catalogue.default.pricing.long_context.above_input_tokens == 100


def test_options_are_validated_by_the_adapter_they_belong_to():
    catalogue = parse_catalogue(_with(["models", 0, "options"], {"effort": "high"}))

    assert catalogue.default.options.effort == "high"


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(_config(models=[_entry(), _entry()]), id="duplicate-id"),
        pytest.param(_config(default="anthropic:other"), id="default-not-listed"),
        pytest.param(_config(models=[]), id="no-models"),
        pytest.param(_without(["pricing_version"]), id="no-pricing-version"),
        pytest.param(_with(["pricing_version"], ""), id="empty-pricing-version"),
        pytest.param(_with(["surprise"], 1), id="unknown-top-level-field"),
        pytest.param(_with(["models", 0, "surprise"], 1), id="unknown-entry-field"),
        pytest.param(_with(["models", 0, "adapter"], "made-up"), id="unknown-adapter"),
        pytest.param(_with(["models", 0, "residency"], "eu"), id="unknown-residency"),
        pytest.param(_with(["models", 0, "pricing", "input"], "-1"), id="negative-price"),
        pytest.param(_with(["models", 0, "pricing", "surprise"], "1"), id="unknown-price"),
        pytest.param(_without(["models", 0, "pricing", "cache_write_1h"]), id="missing-price"),
        pytest.param(
            _with(["models", 0, "pricing", "residency_multiplier"], "0"), id="zero-multiplier"
        ),
        pytest.param(_without(["models", 0, "capabilities", "reasoning"]), id="missing-cap"),
        pytest.param(
            _with(["models", 0, "capabilities", "context_window"], 0), id="zero-context-window"
        ),
        pytest.param(_with(["models", 0, "options"], {"effort": "turbo"}), id="bad-effort"),
        pytest.param(_with(["models", 0, "options"], {"temperature": 0.2}), id="unknown-option"),
        pytest.param(
            _with(["models", 0, "default_max_output_tokens"], 0),
            id="zero-max-output",
        ),
        pytest.param(
            _with(["models", 0, "default_max_output_tokens"], 9_000),
            id="max-output-above-capability",
        ),
    ],
)
def test_an_invalid_config_is_refused(config):
    with pytest.raises(CatalogueError):
        parse_catalogue(copy.deepcopy(config))


def test_a_file_is_loaded_from_any_path(tmp_path):
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(_config()))

    assert load_catalogue(path).default.id == "anthropic:m"


@pytest.mark.parametrize(
    "text", ["models: [unclosed", "- just\n- a list\n", ""], ids=["bad-yaml", "a-list", "empty"]
)
def test_a_malformed_file_is_refused_naming_the_file(tmp_path, text):
    path = tmp_path / "models.yaml"
    path.write_text(text)

    with pytest.raises(CatalogueError, match="models.yaml"):
        load_catalogue(path)


def test_an_invalid_file_is_refused_naming_the_file_and_the_field(tmp_path):
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(_with(["models", 0, "residency"], "eu")))

    with pytest.raises(CatalogueError, match=r"models\.yaml.*residency"):
        load_catalogue(path)


def test_a_missing_file_is_refused_naming_the_file(tmp_path):
    with pytest.raises(CatalogueError, match="nowhere.yaml"):
        load_catalogue(tmp_path / "nowhere.yaml")


def test_a_price_written_as_a_float_is_refused_so_no_binary_rounding_creeps_in():
    with pytest.raises(CatalogueError, match="cache_read"):
        parse_catalogue(_with(["models", 0, "pricing", "cache_read"], 0.1))


def test_an_integer_price_is_exact_and_accepted():
    catalogue = parse_catalogue(_with(["models", 0, "pricing", "output"], 5))

    assert catalogue.default.pricing.output == Decimal(5)


def test_an_invalid_option_names_the_entry_it_belongs_to():
    with pytest.raises(CatalogueError, match=r"anthropic:m.*options.*effort"):
        parse_catalogue(_with(["models", 0, "options"], {"effort": "turbo"}))


def test_openai_effort_requires_reasoning_capability():
    entry = _entry("openai:test", adapter="openai", provider="openai", options={"effort": "low"})
    with pytest.raises(CatalogueError, match=r"openai:test.*effort.*reasoning"):
        parse_catalogue(_config(default=entry["id"], models=[entry]))


@pytest.mark.parametrize(
    ("model_id", "short", "long"),
    [
        (LUNA, ("0.10", "0.50", "0.01", "0.125", "0.25"), ("0.20", "0.75", "0.02", "0.25", "0.50")),
        (TERRA, ("1", "5", "0.05", "1.25", "2.50"), ("2", "7.50", "0.10", "2.50", "5")),
        (SOL, ("2", "10", "0.10", "2.50", "5"), ("4", "15", "0.20", "5", "10")),
    ],
)
def test_openai_models_have_verified_standard_rates_and_capabilities(
    shipped, model_id, short, long
):
    entry = shipped.get(model_id)
    assert entry.adapter == entry.provider == "openai"
    assert entry.model_name == model_id.removeprefix("openai:")
    assert entry.residency == Residency.CLOUD
    assert entry.capabilities.context_window == 1_050_000
    assert entry.capabilities.max_output_tokens == 128_000
    assert entry.capabilities.tool_calling and entry.capabilities.parallel_tool_calls
    assert (
        entry.capabilities.streaming
        and entry.capabilities.reasoning
        and entry.capabilities.prompt_caching
    )
    assert entry.default_max_output_tokens == 8000
    assert entry.pricing.pricing_version == "2026-12-19"
    assert (
        entry.pricing.input,
        entry.pricing.output,
        entry.pricing.cache_read,
        entry.pricing.cache_write_5m,
        entry.pricing.cache_write_1h,
    ) == tuple(map(Decimal, short))
    assert entry.pricing.long_context == LongContextTier(272000, *map(Decimal, long))


def test_openai_long_context_includes_cached_input_and_prices_the_whole_call(shipped):
    pricing = shipped.get(SOL).pricing
    # 272,000 total input: 2k ordinary + 250k read + 10k short + 10k long writes.
    short = Usage(2000, 1000, 250000, 20000, 10000)
    long = Usage(2001, 1000, 250000, 20000, 10000)
    assert cost_usd(short, pricing) == Decimal("0.114")
    assert cost_usd(long, pricing) == Decimal("0.223004")
