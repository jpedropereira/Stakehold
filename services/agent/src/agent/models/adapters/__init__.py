"""The adapter registry: what each adapter name in the catalogue means.

A persona names catalogue ids and a catalogue entry names an adapter; nothing else names an adapter
class (docs/providers.md). Each adapter validates its own `options`.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent.models.adapters import anthropic as _anthropic
from agent.models.adapters import openai as _openai
from agent.models.port import ChatModel
from pydantic import BaseModel

if TYPE_CHECKING:
    from agent.models.catalogue import CatalogueEntry


def _build_anthropic(entry: "CatalogueEntry", client: Any = None, **kwargs: Any) -> ChatModel:
    if client is None:
        # The key comes from the environment (ANTHROPIC_API_KEY), never from code or the catalogue.
        client = _anthropic.anthropic.AsyncAnthropic(max_retries=0)
    return _anthropic.AnthropicChatModel(
        model_name=entry.model_name,
        capabilities=entry.capabilities,
        options=entry.options,
        default_max_output_tokens=entry.default_max_output_tokens,
        client=client,
        **kwargs,
    )


def _build_openai(entry: "CatalogueEntry", client: Any = None, **kwargs: Any) -> ChatModel:
    if client is None:
        client = _openai.AsyncOpenAI(max_retries=0)
    return _openai.OpenAIChatModel(
        model_name=entry.model_name,
        capabilities=entry.capabilities,
        options=entry.options,
        default_max_output_tokens=entry.default_max_output_tokens,
        client=client,
        **kwargs,
    )


@dataclass(frozen=True)
class Adapter:
    options: type[BaseModel]
    build: Callable[..., ChatModel]


ADAPTERS: Mapping[str, Adapter] = {
    "anthropic": Adapter(_anthropic.AnthropicOptions, _build_anthropic),
    "openai": Adapter(_openai.OpenAIOptions, _build_openai),
}

ADAPTER_OPTIONS: Mapping[str, type[BaseModel]] = {
    name: adapter.options for name, adapter in ADAPTERS.items()
}


def build_chat_model(entry: "CatalogueEntry", **kwargs: Any) -> ChatModel:
    """The `ChatModel` for a catalogue entry. `kwargs` go to the adapter, e.g. a `client`."""
    return ADAPTERS[entry.adapter].build(entry, **kwargs)
