"""Model providers: adapters between the neutral conversation and a vendor API.

``create_provider`` is the only place that maps a configured model's
``provider`` setting to an implementation. Adding a vendor means adding a
module here and one branch there; the agent loop does not change.
"""

from __future__ import annotations

from typing import Any

from .base import ModelProvider, ProviderError
from .anthropic_messages import AnthropicMessagesProvider
from .openai_compatible import OpenAICompatibleProvider
from .openai_responses import OpenAIResponsesProvider

# openai_compatible: /chat/completions, which most services speak. openai_responses: OpenAI's
# /responses, which its newest models need for tools (the OpenAI preset uses it). anthropic: Anthropic's
# /messages, which has prompt caching (the Claude preset uses it).
PROVIDER_KINDS = ("openai_compatible", "openai_responses", "anthropic")

__all__ = ["ModelProvider", "ProviderError", "PROVIDER_KINDS", "create_provider"]


def create_provider(model: dict[str, Any], no_thinking: bool = False) -> ModelProvider:
    """Build the provider for one entry of the ``models`` settings, with the user's choices for it
    (``thinking``, ``max_reply_tokens``).

    ``no_thinking`` asks a reasoning model on this computer or the user's own server to answer without
    hidden thinking, for short tasks (``OpenAICompatibleProvider``); the Responses and Anthropic providers
    ignore it (current Claude models cannot stop thinking).
    """
    from ..network import is_private_model

    kind = model.get("provider")
    thinking = str(model.get("thinking") or "")
    reply = int(model.get("max_reply_tokens") or 0)
    if kind == "openai_compatible":
        return OpenAICompatibleProvider(base_url=model["base_url"], model=model["model"],
                                        api_key=model.get("api_key", ""), headers=model.get("headers") or {},
                                        thinking=thinking, max_reply_tokens=reply, private=is_private_model(model),
                                        thinking_off=no_thinking)
    if kind == "anthropic":
        return AnthropicMessagesProvider(base_url=model["base_url"], model=model["model"],
                                         api_key=model.get("api_key", ""), headers=model.get("headers") or {},
                                         thinking=thinking, max_reply_tokens=reply)
    if kind == "openai_responses":
        return OpenAIResponsesProvider(base_url=model["base_url"], model=model["model"],
                                       api_key=model.get("api_key", ""), headers=model.get("headers") or {},
                                       thinking=thinking, max_reply_tokens=reply)
    raise ProviderError(f"unknown model provider '{kind}'")
