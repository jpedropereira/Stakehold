"""The model catalogue: which models `agent` can run on, and what each costs.

It's a config file (`config/models.yaml`), not code, so a price change or a new model is a reviewed
edit to data. Each entry maps a catalogue id to an adapter, the provider's model name, the model's
capabilities, its per-token pricing and its residency class, which consent routing filters on
(docs/providers.md, and docs/architecture.md, "Consent and model routing").

Every price in the file carries the catalogue's `pricing_version`, which each `model_calls` row
snapshots, so a later price change never rewrites past cost (.claude/rules/consumption.md).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import yaml
from agent.models.adapters import ADAPTER_OPTIONS
from agent.models.binding import ModelRef
from agent.models.pricing import LongContextTier, Pricing
from agent.models.types import ModelCapabilities
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

# Service-root-relative, as data-store's config is. AGENT_MODEL_CATALOGUE overrides it, and a
# relative value is resolved against the service root too (`settings.py`), not the working
# directory, so it means the same file wherever `agent serve` starts.
SERVICE_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CATALOGUE_PATH = SERVICE_ROOT / "config" / "models.yaml"


class CatalogueError(ValueError):
    """The catalogue file is missing, malformed or invalid."""


class UnknownModel(KeyError):
    """A catalogue id that isn't in the catalogue."""


class Residency(StrEnum):
    CLOUD = "cloud"
    LOCAL = "local"


@dataclass(frozen=True)
class CatalogueEntry:
    id: str
    adapter: str
    provider: str
    model_name: str
    residency: Residency
    capabilities: ModelCapabilities
    pricing: Pricing
    # Used when a request sets no output limit. None means the model's own maximum.
    default_max_output_tokens: int | None
    # Validated by the adapter's own options model.
    options: Any

    @property
    def model_ref(self) -> ModelRef:
        return ModelRef(self.id, self.provider, self.model_name, self.pricing, self.adapter)


@dataclass(frozen=True)
class Catalogue:
    pricing_version: str
    default_id: str
    entries: Mapping[str, CatalogueEntry]

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(self.entries)

    @property
    def default(self) -> CatalogueEntry:
        return self.entries[self.default_id]

    def get(self, catalogue_id: str) -> CatalogueEntry:
        try:
            return self.entries[catalogue_id]
        except KeyError:
            raise UnknownModel(catalogue_id) from None


# -- the file's shape ---------------------------------------------------------------------------


def _no_float(value: Any) -> Any:
    # A YAML float is already binary-rounded by the time it's read, so a price must be written as a
    # string (or an integer) to stay exact.
    if isinstance(value, float):
        raise ValueError('write prices as quoted strings, e.g. "0.10", not as floats')
    return value


Price = Annotated[Decimal, BeforeValidator(_no_float), Field(ge=0)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Capabilities(_Strict):
    tool_calling: bool
    parallel_tool_calls: bool
    streaming: bool
    context_window: Annotated[int, Field(gt=0)]
    max_output_tokens: Annotated[int, Field(gt=0)]
    prompt_caching: bool
    reasoning: bool


class _Rates(_Strict):
    input: Price
    output: Price
    cache_read: Price
    cache_write_5m: Price
    cache_write_1h: Price


class _LongContext(_Rates):
    above_input_tokens: Annotated[int, Field(ge=0)]


class _Pricing(_Rates):
    residency_multiplier: Annotated[Decimal, BeforeValidator(_no_float), Field(gt=0)] = Decimal(1)
    long_context: _LongContext | None = None


class _Entry(_Strict):
    id: Annotated[str, Field(min_length=1)]
    adapter: str
    provider: Annotated[str, Field(min_length=1)]
    model_name: Annotated[str, Field(min_length=1)]
    residency: Residency
    capabilities: _Capabilities
    pricing: _Pricing
    default_max_output_tokens: Annotated[int, Field(gt=0)] | None = None
    options: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> "_Entry":
        if self.adapter not in ADAPTER_OPTIONS:
            known = ", ".join(sorted(ADAPTER_OPTIONS))
            raise ValueError(f"unknown adapter {self.adapter!r} (known: {known})")
        limit = self.default_max_output_tokens
        if limit is not None and limit > self.capabilities.max_output_tokens:
            raise ValueError("default_max_output_tokens is above the model's max_output_tokens")
        return self


class _File(_Strict):
    pricing_version: Annotated[str, Field(min_length=1)]
    default: str
    models: Annotated[list[_Entry], Field(min_length=1)]

    @model_validator(mode="after")
    def _check(self) -> "_File":
        ids = [entry.id for entry in self.models]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate model ids: {', '.join(duplicates)}")
        if self.default not in ids:
            raise ValueError(f"default {self.default!r} isn't one of the listed models")
        return self


# -- loading ------------------------------------------------------------------------------------


def load_catalogue(path: Path | str) -> Catalogue:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text())
    except OSError as exc:
        raise CatalogueError(f"{path}: can't be read ({type(exc).__name__})") from None
    except yaml.YAMLError as exc:
        raise CatalogueError(f"{path}: not valid YAML ({exc})") from None
    try:
        return parse_catalogue(data)
    except CatalogueError as exc:
        raise CatalogueError(f"{path}: {exc}") from None


def parse_catalogue(data: Any) -> Catalogue:
    if not isinstance(data, Mapping):
        raise CatalogueError("the catalogue must be a mapping")
    try:
        parsed = _File.model_validate(data)
        entries = {entry.id: _build(entry, parsed.pricing_version) for entry in parsed.models}
    except ValidationError as exc:
        raise CatalogueError(f"invalid catalogue: {_describe(exc)}") from None
    return Catalogue(parsed.pricing_version, parsed.default, entries)


def _build(entry: _Entry, pricing_version: str) -> CatalogueEntry:
    try:
        options = ADAPTER_OPTIONS[entry.adapter].model_validate(entry.options)
    except ValidationError as exc:
        raise CatalogueError(f"{entry.id}: options: {_describe(exc)}") from None
    if (
        entry.adapter == "openai"
        and options.effort is not None
        and not entry.capabilities.reasoning
    ):
        raise CatalogueError(f"{entry.id}: options.effort requires capabilities.reasoning")
    tier = entry.pricing.long_context
    pricing = Pricing(
        pricing_version=pricing_version,
        input=entry.pricing.input,
        output=entry.pricing.output,
        cache_read=entry.pricing.cache_read,
        cache_write_5m=entry.pricing.cache_write_5m,
        cache_write_1h=entry.pricing.cache_write_1h,
        residency_multiplier=entry.pricing.residency_multiplier,
        long_context=(
            None
            if tier is None
            else LongContextTier(
                above_input_tokens=tier.above_input_tokens,
                input=tier.input,
                output=tier.output,
                cache_read=tier.cache_read,
                cache_write_5m=tier.cache_write_5m,
                cache_write_1h=tier.cache_write_1h,
            )
        ),
    )
    return CatalogueEntry(
        id=entry.id,
        adapter=entry.adapter,
        provider=entry.provider,
        model_name=entry.model_name,
        residency=entry.residency,
        capabilities=ModelCapabilities(**entry.capabilities.model_dump()),
        pricing=pricing,
        default_max_output_tokens=entry.default_max_output_tokens,
        options=options,
    )


def _describe(exc: ValidationError) -> str:
    problems = [
        f"{'.'.join(str(part) for part in error['loc']) or '(top level)'}: {error['msg']}"
        for error in exc.errors()
    ]
    return "; ".join(problems)
