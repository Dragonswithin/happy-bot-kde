"""Vendor-neutral conversation types shared by the agent loop and providers.

The agent loop builds a list of ``Message`` objects; a provider translates
that list into one vendor's wire format and yields ``ProviderEvent`` objects
back. Nothing here knows about HTTP, a particular model API, or any tool.

Roles: ``system`` (instructions), ``user``, ``assistant`` (text and/or tool
calls) and ``tool`` (the result of one tool call, linked by ``tool_call_id``).
An assistant message that requested tools must be followed by exactly one
``tool`` message per call before the next model request; ``trim_history``
preserves that by only ever dropping whole user turns.

``echo`` on an assistant message and on a tool call is opaque JSON text a
provider asked to have sent back unchanged with later requests (some
services refuse a follow-up request without their reasoning or signatures).
Only the provider that wrote it reads it; everything else passes it along.

``context`` on a user message is background about the user's application
that is not part of what they typed, and ``private`` on a tool message marks
what a tool read inside one of their applications. Both are kept with the
history but reach a model only through ``app_context.for_model``, which
decides per model what it may see; providers never read them.

``sent`` on a user message is when the user sent it (Unix seconds, 0 when
unknown, as in chats saved before it was recorded). ``ask_stream`` stamps each
user message with its own local date and time from it before a request, so
the model can tell when each part of a long or resumed chat was said.

``images`` on a user message are absolute paths of PNG pictures sent with
it (a screenshot of the user's application). A provider sends each one that
still exists as an image part (``providers.base.image_data_url``); the files
live in the runtime directory, so an old conversation reopened after logout
simply has none. ``app_context.for_model`` keeps them only for a model the
user marked as seeing pictures (``vision``) and allowed to see the app.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Rough characters-per-token ratio used only to decide when history is too
# long for a model's context window. It errs on the side of trimming early.
CHARS_PER_TOKEN = 3


@dataclass(frozen=True)
class ToolCall:
    """A model's request to run one tool. ``arguments_error`` is set when the
    model produced arguments that are not a JSON object; ``arguments`` is then empty."""

    id: str
    name: str
    arguments: dict[str, Any]
    arguments_error: str = ""
    echo: str = ""


@dataclass(frozen=True)
class Message:
    role: str
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str = ""
    echo: str = ""
    context: str = ""
    private: bool = False
    images: tuple[str, ...] = ()
    # Exact spans of a MIME envelope and complete attachment excerpts in this tool result. Account-bound
    # digests verify that the text still matches after history privacy filtering.
    mail_parts: tuple[tuple[int, int, str], ...] = ()
    sent: float = 0.0  # Unix seconds when the user sent this message; 0 = unknown


@dataclass(frozen=True)
class ToolSpec:
    """What a model is told about a tool: name, purpose and JSON-schema parameters."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ThinkingDelta:
    """The model produced hidden reasoning; carries no content, only liveness."""


@dataclass(frozen=True)
class ToolCallReady:
    call: ToolCall


@dataclass(frozen=True)
class TurnEnd:
    """End of one model response. ``stop_reason`` is the provider's own word for why. ``input_tokens`` is the
    whole prompt; ``cache_read_tokens`` and ``cache_write_tokens`` are the parts of it the service read from
    or wrote to its prompt cache (providers/anthropic_messages.py), priced apart by spend.py."""

    stop_reason: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    echo: str = ""  # the reply's ``Message.echo``
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


ProviderEvent = TextDelta | ThinkingDelta | ToolCallReady | TurnEnd


def message_chars(message: Message) -> int:
    size = len(message.text)
    for call in message.tool_calls:
        size += len(call.name) + len(str(call.arguments))
    return size


DIGEST_TURNS = 20
DIGEST_CHARS = 160


def _digest(dropped: list[list[Message]]) -> Message:
    """A short system note of the turns left out: each request, the tools it used and how the answer began."""
    lines = ["Earlier in this conversation (shortened to fit; the details are no longer available):"]
    for turn in dropped[-DIGEST_TURNS:]:
        request = next((message.text for message in turn if message.role == "user"), "")
        tools = sorted({call.name for message in turn for call in message.tool_calls})
        answer = next((message.text for message in reversed(turn) if message.role == "assistant" and message.text), "")
        line = f"- The user asked: {' '.join(request.split())[:DIGEST_CHARS]}"
        if tools:
            line += f" (tools used: {', '.join(tools)})"
        if answer:
            line += f"; you answered: {' '.join(answer.split())[:DIGEST_CHARS]}"
        lines.append(line)
    if len(dropped) > DIGEST_TURNS:
        lines.insert(1, f"- ({len(dropped) - DIGEST_TURNS} earlier requests not listed)")
    return Message("system", "\n".join(lines))


def trim_history(history: list[Message], context_window: int) -> list[Message]:
    """Drop the oldest whole user turns until the history fits about 70% of the window.

    The dropped turns are replaced by one short digest (``_digest``: each
    request, its tools and the start of the answer) after the system
    messages, so the model still knows what came before. System messages and
    the most recent turn are always kept, so one oversized turn is sent as is
    and the provider reports the failure.
    """
    budget = int(context_window * CHARS_PER_TOKEN * 0.7)
    system = [message for message in history if message.role == "system"]
    rest = [message for message in history if message.role != "system"]
    turns: list[list[Message]] = []
    for message in rest:
        if message.role == "user" or not turns:
            turns.append([])
        turns[-1].append(message)
    total = sum(message_chars(message) for message in history)
    dropped: list[list[Message]] = []
    while len(turns) > 1 and total > budget:
        dropped.append(turns.pop(0))
        total -= sum(message_chars(message) for message in dropped[-1])
    digest = [_digest(dropped)] if dropped else []
    return system + digest + [message for turn in turns for message in turn]
