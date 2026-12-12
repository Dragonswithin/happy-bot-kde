"""Provider for Anthropic's Messages API (``POST <base_url>/messages``), the ``anthropic`` provider kind.

Claude is also reachable through Anthropic's OpenAI-compatible endpoint (openai_compatible.py), but that
layer does not support prompt caching, hides thinking and drops some settings. This adapter speaks the
native format, so the large unchanging start of every request (the tool descriptions and Happy Bot's
instructions, about 22,000 tokens) is read from Anthropic's prompt cache at a fraction of the input price
instead of being paid in full on every step of a turn. It is configured like the others: ``base_url`` (the
API root, ``https://api.anthropic.com/v1``), a model id, the API key (sent as ``x-api-key``) and optional
extra headers. Uses only ``urllib``.

The request (``_body``):

- ``tools`` and ``system``: an explicit ``cache_control`` breakpoint on the last tool and another on the
  system text (every system message of the conversation, joined in order). Tools render first; they rarely
  change, while the instructions carry the user's remembered facts and may change between requests, so the
  tool descriptions keep their own cache entry when only the instructions changed.
- top-level ``cache_control``: automatic caching, which moves a second breakpoint to the end of the
  conversation on every request, so each step of a turn reads everything before it from the cache.
- ``messages``: user and assistant turns alternate, as the API requires (``_wire_messages``). Tool results
  become ``tool_result`` blocks in a user message, one message for a run of results, with the user's next
  words after them when they follow directly; pictures are base64 ``image`` blocks before the text.
- ``thinking``: adaptive, with ``block_binding.prefix_mismatch_behavior: "drop_block"`` and its beta header
  (``BETA``). Current Claude models always think, and each thinking block is bound to the conversation
  before it; Happy Bot sometimes edits earlier turns (trimming a long conversation, annotating a choices
  card, a one-request recovery hint in the system prompt), and with this setting the API drops the thinking
  that no longer matches instead of refusing the request. The model's ``thinking`` setting, when it is a
  level, is sent as ``output_config.effort`` ("off" as "low": these models cannot stop thinking).
- ``max_tokens``: the model's ``max_reply_tokens``, else ``DEFAULT_MAX_TOKENS`` (the API requires one).
- No sampling options: the current API version refuses ``temperature`` and ``top_p``.

A model or account that refuses one of ``OPTIONAL_KEYS`` with HTTP 400 is asked again without it, as
openai_compatible.py does.

The reply streams as server-sent events (``content_block_start`` / ``_delta`` / ``_stop``, then
``message_delta``). Text is yielded as it arrives, thinking as ``ThinkingDelta`` (its text is empty unless
the model summarises), and each ``tool_use`` block, whose input arrives as JSON fragments, is yielded whole
once the stream ends. The reply's blocks as the API sent them, thinking with its signature included, are
kept as the assistant message's ``echo`` (tagged with ``base_url``, as openai_compatible.py does) and sent
back verbatim on the next request, so the thinking stays valid and the prefix stays byte-identical for the
cache. An echo whose text or tool calls no longer match the message is not used (the turn is rebuilt from
the message, without its thinking), so an earlier turn Happy Bot rewrote is sent as rewritten.

``TurnEnd.input_tokens`` is the whole prompt (uncached, written to the cache and read from it), the size
the context meter shows; ``cache_read_tokens`` and ``cache_write_tokens`` say how much of it was which, for
the spending record (spend.py ``cost``). A ``refusal`` stop with nothing written is raised as
``ProviderError``, so the request goes on to the next model in the user's order.

Blocking: ``stream`` blocks on network reads, up to ``timeout`` seconds between chunks; it checks
``cancel`` after every line and closes the connection when cancelled or when the generator is closed.
"""

from __future__ import annotations

import http.client
import json
import threading
from typing import Any, Iterator, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request

from ..conversation import Message, ProviderEvent, TextDelta, ThinkingDelta, ToolCall, ToolCallReady, ToolSpec, TurnEnd
from ..network import urlopen
from .base import ProviderError, image_data_url
from .openai_compatible import DEFAULT_TIMEOUT_SECONDS, _echo_for, _explain_http_error, _make_echo

API_VERSION = "2026-10-21"
BETA = "thinking-binding-controls-2026-08-01"  # lets a request set thinking.block_binding
DEFAULT_MAX_TOKENS = 64000  # streamed, so a long reply cannot time out the request
EPHEMERAL = {"type": "ephemeral"}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Request fields a model or account may refuse with HTTP 400; each is dropped in turn and the request retried.
OPTIONAL_KEYS = ("thinking", "output_config", "cache_control")


def _headers(api_key: str, extra: dict[str, str], beta: bool) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream",
               "anthropic-version": API_VERSION}
    if api_key:
        headers["x-api-key"] = api_key
    if beta:
        headers["anthropic-beta"] = BETA
    headers.update(extra)
    return headers


def _image_block(url: str) -> dict[str, Any]:
    media, _, data = url.removeprefix("data:").partition(";base64,")
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}


def _turn_blocks(message: Message, base_url: str) -> list[dict[str, Any]]:
    """An assistant message's content blocks: the echo of the reply when it still matches, else rebuilt."""
    echoed = _echo_for(message.echo, base_url).get("content")
    if isinstance(echoed, list) and all(isinstance(block, dict) for block in echoed):
        # Only while it says what the message says: Happy Bot rewrites some earlier turns (the arguments of
        # old memory-tool calls are blanked, ask_stream.py ``_model_memory``), and the echo must not undo that.
        uses = [(block.get("id"), block.get("name"), block.get("input")) for block in echoed if block.get("type") == "tool_use"]
        text = "".join(str(block.get("text", "")) for block in echoed if block.get("type") == "text")
        if uses == [(call.id, call.name, dict(call.arguments)) for call in message.tool_calls] \
                and text.strip() == message.text.strip():
            return echoed
    blocks: list[dict[str, Any]] = [{"type": "text", "text": message.text}] if message.text.strip() else []
    blocks += [{"type": "tool_use", "id": call.id, "name": call.name, "input": dict(call.arguments)}
               for call in message.tool_calls]
    return blocks


def _wire_messages(messages: Sequence[Message], base_url: str) -> tuple[str, list[dict[str, Any]]]:
    """The joined system text and the alternating user/assistant messages (see the module docstring)."""
    system: list[str] = []
    wire: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            if message.text.strip():
                system.append(message.text)
            continue
        if message.role == "tool":
            role, blocks = "user", [{"type": "tool_result", "tool_use_id": message.tool_call_id,
                                     "content": message.text or "(no output)"}]
        elif message.role == "assistant":
            role, blocks = "assistant", _turn_blocks(message, base_url)
        else:
            pictures = [_image_block(url) for url in map(image_data_url, message.images) if url]
            role = "user"
            blocks = pictures + ([{"type": "text", "text": message.text}] if message.text.strip() else [])
        if not blocks:
            continue
        if wire and wire[-1]["role"] == role:
            wire[-1]["content"].extend(blocks)  # results and the words after them go in one user message
        else:
            wire.append({"role": role, "content": blocks})
    return "\n\n".join(system), wire


def _finish_tool_use(block: dict[str, Any], raw: str) -> ToolCall:
    raw = raw.strip()
    if not raw:
        return ToolCall(block["id"], block["name"], dict(block.get("input") or {}))
    try:
        arguments = json.loads(raw)
    except ValueError as error:
        return ToolCall(block["id"], block["name"], {}, f"arguments were not valid JSON ({error})")
    if not isinstance(arguments, dict):
        return ToolCall(block["id"], block["name"], {}, "arguments must be a JSON object")
    block["input"] = arguments
    return ToolCall(block["id"], block["name"], arguments)


class AnthropicMessagesProvider:
    def __init__(self, base_url: str, model: str, api_key: str = "", timeout: float = DEFAULT_TIMEOUT_SECONDS,
                 headers: dict[str, str] | None = None, thinking: str = "", max_reply_tokens: int = 0) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.headers = dict(headers or {})
        self.thinking = thinking
        self.max_reply_tokens = max_reply_tokens

    def _body(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> dict[str, Any]:
        system, wire = _wire_messages(messages, self.base_url)
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_reply_tokens or DEFAULT_MAX_TOKENS,
            "stream": True,
            "messages": wire,
            "cache_control": dict(EPHEMERAL),
            "thinking": {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
        }
        if tools:
            body["tools"] = [{"name": tool.name, "description": tool.description, "input_schema": tool.parameters}
                             for tool in tools]
        if tools:
            body["tools"][-1]["cache_control"] = dict(EPHEMERAL)
        if system:
            body["system"] = [{"type": "text", "text": system, "cache_control": dict(EPHEMERAL)}]
        effort = "low" if self.thinking == "off" else self.thinking
        if effort in EFFORTS:
            body["output_config"] = {"effort": effort}
        return body

    def _open(self, body: dict[str, Any]) -> Any:
        request = Request(f"{self.base_url}/messages", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                          headers=_headers(self.api_key, self.headers, "thinking" in body), method="POST")
        try:
            return urlopen(request, timeout=self.timeout)
        except HTTPError as error:
            with error:
                optional = next((key for key in OPTIONAL_KEYS if key in body), None)
                if error.code == 400 and optional:
                    return self._open({key: value for key, value in body.items() if key != optional})
                raise ProviderError(_explain_http_error(error, self.base_url)) from error
        except (URLError, TimeoutError, OSError, http.client.HTTPException) as error:
            reason = getattr(error, "reason", error)
            raise ProviderError(f"Could not reach the model at {self.base_url}: {reason}") from error

    def stream(self, messages: Sequence[Message], tools: Sequence[ToolSpec],
               cancel: threading.Event) -> Iterator[ProviderEvent]:
        response = self._open(self._body(messages, tools))
        blocks: dict[int, dict[str, Any]] = {}  # the reply's content blocks by index, as the API sends them
        partial: dict[int, list[str]] = {}  # tool_use input JSON fragments by block index
        usage: dict[str, int] = {}
        stop_reason, wrote = "", False
        try:
            for raw in response:
                if cancel.is_set():
                    stop_reason = "cancelled"
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    event = json.loads(line[5:].strip())
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get("type")
                if kind == "error":
                    error = event.get("error") or {}
                    detail = error.get("message") if isinstance(error, dict) else error
                    raise ProviderError(f"The model service reported an error: {str(detail)[:300]}")
                if kind == "message_start":
                    usage.update({key: value for key, value in ((event.get("message") or {}).get("usage") or {}).items()
                                  if isinstance(value, int)})
                elif kind == "content_block_start":
                    block = dict(event.get("content_block") or {})
                    blocks[int(event.get("index", len(blocks)))] = block
                    if block.get("type") in ("thinking", "redacted_thinking"):
                        yield ThinkingDelta()
                    elif block.get("type") == "text" and block.get("text"):
                        wrote = True
                        yield TextDelta(str(block["text"]))
                elif kind == "content_block_delta":
                    index, delta = int(event.get("index", 0)), event.get("delta") or {}
                    block = blocks.setdefault(index, {"type": "text", "text": ""})
                    if delta.get("type") == "text_delta":
                        block["text"] = block.get("text", "") + str(delta.get("text", ""))
                        wrote = True
                        yield TextDelta(str(delta.get("text", "")))
                    elif delta.get("type") == "thinking_delta":
                        block["thinking"] = block.get("thinking", "") + str(delta.get("thinking", ""))
                        yield ThinkingDelta()
                    elif delta.get("type") == "signature_delta":
                        block["signature"] = block.get("signature", "") + str(delta.get("signature", ""))
                    elif delta.get("type") == "input_json_delta":
                        partial.setdefault(index, []).append(str(delta.get("partial_json", "")))
                elif kind == "message_delta":
                    stop_reason = str((event.get("delta") or {}).get("stop_reason") or stop_reason)
                    usage.update({key: value for key, value in (event.get("usage") or {}).items()
                                  if isinstance(value, int)})
        except (TimeoutError, OSError, http.client.HTTPException) as error:
            raise ProviderError(f"The connection to the model was lost: {error}") from error
        finally:
            response.close()
        if stop_reason == "refusal" and not wrote:
            raise ProviderError("The model declined this request.")
        ordered = [blocks[index] for index in sorted(blocks)]
        if stop_reason != "cancelled":
            for index in sorted(blocks):
                block = blocks[index]
                if block.get("type") == "tool_use" and block.get("id") and block.get("name"):
                    yield ToolCallReady(_finish_tool_use(block, "".join(partial.get(index, []))))
        read, written = usage.get("cache_read_input_tokens", 0), usage.get("cache_creation_input_tokens", 0)
        yield TurnEnd(
            stop_reason=stop_reason,
            input_tokens=usage.get("input_tokens", 0) + read + written,
            output_tokens=usage.get("output_tokens", 0),
            echo=_make_echo({"content": ordered} if ordered and stop_reason != "cancelled" else {}, self.base_url),
            cache_read_tokens=read,
            cache_write_tokens=written,
        )
