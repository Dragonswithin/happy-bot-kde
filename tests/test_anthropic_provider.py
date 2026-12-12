"""Tests for src/happy_bot/providers/anthropic_messages.py, the provider for Anthropic's Messages API.

The requests it builds are checked field by field (cache breakpoints, thinking bound with ``drop_block``,
effort, no sampling options), the conversation's shape on the wire (tool results gathered into one user
message, pictures as base64 blocks, the reply's own blocks sent back verbatim while they still match),
and a streamed reply, given as the server-sent event lines the API documents, turned into Happy Bot's
events with the cache counts. Nothing is sent over the network: ``urlopen`` is replaced. Also the
spending record's pricing of cached tokens (spend.py) and the settings that select the provider.
"""

from __future__ import annotations

import base64
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import spend  # noqa: E402
from happy_bot.conversation import Message, TextDelta, ThinkingDelta, ToolCall, ToolCallReady, ToolSpec, TurnEnd  # noqa: E402
from happy_bot.providers import ProviderError, create_provider  # noqa: E402
from happy_bot.providers import anthropic_messages as anthropic  # noqa: E402
from happy_bot.settings import SettingsError, validate_settings  # noqa: E402

BASE = "https://api.anthropic.com/v1"
TOOL = ToolSpec("find_files", "Find files.", {"type": "object", "properties": {"query": {"type": "string"}}})


def sse(*events: dict) -> list[bytes]:
    lines = []
    for event in events:
        lines += [f"event: {event['type']}\n".encode(), f"data: {json.dumps(event)}\n".encode(), b"\n"]
    return lines


class Reply(list):
    closed = False

    def close(self) -> None:
        self.closed = True


REPLY = sse(
    {"type": "message_start", "message": {"usage": {"input_tokens": 40, "cache_creation_input_tokens": 300,
                                                     "cache_read_input_tokens": 22000, "output_tokens": 1}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig=="}},
    {"type": "content_block_stop", "index": 0},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Looking "}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "now."}},
    {"type": "content_block_stop", "index": 1},
    {"type": "ping"},
    {"type": "content_block_start", "index": 2,
     "content_block": {"type": "tool_use", "id": "toolu_1", "name": "find_files", "input": {}}},
    {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": "{\"query\": "}},
    {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": "\"fence\"}"}},
    {"type": "content_block_stop", "index": 2},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 57}},
    {"type": "message_stop"},
)


class RequestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = anthropic.AnthropicMessagesProvider(BASE, "claude-opus-5-5", api_key="sk-test")

    def test_the_prefix_is_cached_and_thinking_survives_edits(self) -> None:
        body = self.provider._body([Message("system", "Be helpful."), Message("system", "Hint."),
                                    Message("user", "hi")], [TOOL])
        self.assertEqual(body["system"], [{"type": "text", "text": "Be helpful.\n\nHint.",
                                           "cache_control": {"type": "ephemeral"}}])
        self.assertEqual(body["cache_control"], {"type": "ephemeral"}, "automatic caching for the conversation")
        self.assertEqual(body["tools"][-1]["cache_control"], {"type": "ephemeral"}, "tools keep their own entry")
        self.assertEqual(body["tools"][0], {"name": "find_files", "description": "Find files.",
                                            "input_schema": TOOL.parameters, "cache_control": {"type": "ephemeral"}})
        self.assertEqual(body["thinking"], {"type": "adaptive",
                                            "block_binding": {"prefix_mismatch_behavior": "drop_block"}})
        self.assertEqual(body["max_tokens"], anthropic.DEFAULT_MAX_TOKENS)
        self.assertTrue(body["stream"])
        for refused in ("temperature", "top_p", "top_k", "output_config"):
            self.assertNotIn(refused, body)
        self.assertNotIn("system", self.provider._body([Message("user", "hi")], [TOOL]))

    def test_the_users_thinking_choice_is_the_effort(self) -> None:
        for chosen, effort in (("high", "high"), ("xhigh", "xhigh"), ("off", "low"), ("", None), ("weird", None)):
            provider = anthropic.AnthropicMessagesProvider(BASE, "m", thinking=chosen, max_reply_tokens=900)
            body = provider._body([Message("user", "hi")], [])
            self.assertEqual(body.get("output_config"), {"effort": effort} if effort else None, chosen)
            self.assertEqual(body["max_tokens"], 900)

    def test_the_conversation_alternates_with_results_and_pictures_in_user_turns(self) -> None:
        png = b"\x89PNG\r\n\x1a\nrest"
        picture = "data:image/png;base64," + base64.b64encode(png).decode()
        call = ToolCall("toolu_1", "find_files", {"query": "fence"})
        _, wire = anthropic._wire_messages([
            Message("system", "S"), Message("user", "find it", images=(picture,)),
            Message("assistant", "Looking.", (call,)), Message("tool", "/home/a/garden.md", tool_call_id="toolu_1"),
            Message("user", "thanks"), Message("assistant", ""), Message("assistant", "Welcome."),
        ], BASE)
        self.assertEqual([turn["role"] for turn in wire], ["user", "assistant", "user", "assistant"])
        self.assertEqual(wire[0]["content"][0]["type"], "image", "pictures before the words")
        self.assertEqual(wire[0]["content"][0]["source"], {"type": "base64", "media_type": "image/png",
                                                           "data": base64.b64encode(png).decode()})
        self.assertEqual(wire[1]["content"], [{"type": "text", "text": "Looking."},
                                              {"type": "tool_use", "id": "toolu_1", "name": "find_files",
                                               "input": {"query": "fence"}}])
        self.assertEqual(wire[2]["content"], [{"type": "tool_result", "tool_use_id": "toolu_1",
                                               "content": "/home/a/garden.md"},
                                              {"type": "text", "text": "thanks"}])
        self.assertEqual(wire[3]["content"], [{"type": "text", "text": "Welcome."}], "an empty turn is left out")

    def test_the_replys_own_blocks_go_back_verbatim_while_they_match(self) -> None:
        blocks = [{"type": "thinking", "thinking": "", "signature": "sig=="},
                  {"type": "tool_use", "id": "toolu_1", "name": "find_files", "input": {"query": "fence"}}]
        echo = anthropic._make_echo({"content": blocks}, BASE)
        call = ToolCall("toolu_1", "find_files", {"query": "fence"})
        _, wire = anthropic._wire_messages([Message("user", "x"), Message("assistant", "", (call,), echo=echo)], BASE)
        self.assertEqual(wire[1]["content"], blocks)
        _, elsewhere = anthropic._wire_messages([Message("user", "x"), Message("assistant", "", (call,), echo=echo)],
                                                "https://gateway.example/v1")
        self.assertNotIn("thinking", [block["type"] for block in elsewhere[1]["content"]], "only to the same service")
        blanked = ToolCall("toolu_1", "find_files", {})  # an old memory call, its arguments hidden
        _, hidden = anthropic._wire_messages([Message("user", "x"), Message("assistant", "", (blanked,), echo=echo)], BASE)
        self.assertEqual(hidden[1]["content"], [{"type": "tool_use", "id": "toolu_1", "name": "find_files", "input": {}}])
        _, retold = anthropic._wire_messages([Message("user", "x"), Message("assistant", "Edited.", (call,), echo=echo)], BASE)
        self.assertEqual(retold[1]["content"][0], {"type": "text", "text": "Edited."})
        other = ToolCall("toolu_2", "find_files", {})
        _, changed = anthropic._wire_messages([Message("user", "x"), Message("assistant", "", (other,), echo=echo)], BASE)
        self.assertEqual([block.get("id") for block in changed[1]["content"]], ["toolu_2"], "rebuilt when calls differ")


class StreamTests(unittest.TestCase):
    def run_stream(self, reply, provider=None):
        provider = provider or anthropic.AnthropicMessagesProvider(BASE, "claude-opus-5-5", api_key="sk-test",
                                                                   headers={"anthropic-workspace-id": "w"})
        sent = []

        def answer(request, timeout):
            sent.append(request)
            return reply

        with mock.patch.object(anthropic, "urlopen", side_effect=answer):
            events = list(provider.stream([Message("system", "S"), Message("user", "find the fence note")], [TOOL],
                                          threading.Event()))
        return events, sent

    def test_a_streamed_reply_becomes_events_with_the_cache_counts(self) -> None:
        reply = Reply(REPLY)
        events, sent = self.run_stream(reply)
        self.assertEqual(sent[0].full_url, BASE + "/messages")
        headers = {key.lower(): value for key, value in sent[0].header_items()}
        self.assertEqual((headers["x-api-key"], headers["anthropic-version"], headers["anthropic-beta"],
                          headers["anthropic-workspace-id"]), ("sk-test", anthropic.API_VERSION, anthropic.BETA, "w"))
        self.assertNotIn("authorization", headers)
        self.assertEqual("".join(event.text for event in events if isinstance(event, TextDelta)), "Looking now.")
        self.assertTrue(any(isinstance(event, ThinkingDelta) for event in events))
        calls = [event.call for event in events if isinstance(event, ToolCallReady)]
        self.assertEqual([(call.id, call.name, call.arguments) for call in calls],
                         [("toolu_1", "find_files", {"query": "fence"})])
        end = events[-1]
        self.assertIsInstance(end, TurnEnd)
        self.assertEqual((end.stop_reason, end.input_tokens, end.output_tokens, end.cache_read_tokens,
                          end.cache_write_tokens), ("tool_use", 22340, 57, 22000, 300))
        content = json.loads(end.echo)["fields"]["content"]
        self.assertEqual(content[0], {"type": "thinking", "thinking": "", "signature": "sig=="})
        self.assertEqual(content[2]["input"], {"query": "fence"}, "the finished input is what goes back")
        self.assertTrue(reply.closed)

    def test_a_refusal_with_nothing_written_moves_on_to_the_next_model(self) -> None:
        refused = Reply(sse({"type": "message_start", "message": {"usage": {"input_tokens": 5}}},
                            {"type": "message_delta", "delta": {"stop_reason": "refusal"}, "usage": {"output_tokens": 0}}))
        with self.assertRaisesRegex(ProviderError, "declined"):
            self.run_stream(refused)
        failed = Reply(sse({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}))
        with self.assertRaisesRegex(ProviderError, "Overloaded"):
            self.run_stream(failed)

    def test_a_refused_option_is_dropped_and_the_request_sent_again(self) -> None:
        provider = anthropic.AnthropicMessagesProvider(BASE, "claude-haiku-4-5", api_key="k", thinking="high")
        bodies = []

        def answer(request, timeout):
            body = json.loads(request.data)
            bodies.append((body, dict(request.header_items())))
            if "thinking" in body:
                raise HTTPError(request.full_url, 400, "bad", {}, None)
            return Reply(REPLY)

        with mock.patch.object(anthropic, "urlopen", side_effect=answer):
            list(provider.stream([Message("user", "x")], [], threading.Event()))
        self.assertEqual(len(bodies), 2)
        self.assertNotIn("thinking", bodies[1][0])
        self.assertEqual(bodies[1][0]["output_config"], {"effort": "high"})
        self.assertNotIn("Anthropic-beta", bodies[1][1], "the beta header goes with the thinking field")


class SettingsAndSpendTests(unittest.TestCase):
    def test_the_provider_is_chosen_by_its_kind_and_cache_prices_validated(self) -> None:
        entry = {"provider": "anthropic", "base_url": BASE, "model": "claude-opus-5-5", "api_key": "k",
                 "input_price": 4, "output_price": 20, "cache_read_price": 0.2, "cache_write_price": 5}
        self.assertIsInstance(create_provider(entry), anthropic.AnthropicMessagesProvider)
        saved = validate_settings({"models": {"claude": entry}})["models"]["claude"]
        self.assertEqual((saved["provider"], saved["cache_read_price"], saved["cache_write_price"]), ("anthropic", 0.2, 5))
        plain = validate_settings({"models": {"m": {**entry, "provider": "openai_compatible", "cache_read_price": 0,
                                                    "cache_write_price": 0}}})["models"]["m"]
        self.assertEqual(plain["cache_read_price"], 0)
        bare = {key: value for key, value in entry.items() if not key.startswith("cache_")}
        self.assertNotIn("cache_read_price", validate_settings({"models": {"m": bare}})["models"]["m"])
        with self.assertRaisesRegex(SettingsError, "cache_read_price"):
            validate_settings({"models": {"m": {**entry, "cache_read_price": -1}}})

    def test_cached_tokens_are_priced_apart(self) -> None:
        model = {"input_price": 4, "output_price": 20, "cache_read_price": 0.2, "cache_write_price": 5}
        # 22,340 tokens read: 22,000 from the cache, 300 written to it, 40 uncached; 57 written by the model.
        self.assertAlmostEqual(spend.cost(model, 22340, 57, 22000, 300),
                               (40 * 4 + 22000 * 0.2 + 300 * 5 + 57 * 20) / 1e6)
        self.assertAlmostEqual(spend.cost({"input_price": 4}, 1000, 0, 800, 0), 1000 * 4 / 1e6, msg="no cache prices")
        self.assertAlmostEqual(spend.cost(model, 100, 0), 100 * 4 / 1e6)
        with mock.patch.object(spend, "ledger_path", return_value=Path(self.tmp()) / "spend.json"):
            spend.record("claude", model, 22340, 57, cache_read=22000, cache_write=300)
            entry = next(iter(json.loads(spend.ledger_path().read_text()).values()))["claude"]
        self.assertEqual((entry["input_tokens"], entry["cache_read_tokens"], entry["cache_write_tokens"]),
                         (22340, 22000, 300))

    def tmp(self) -> str:
        import tempfile
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        return folder


if __name__ == "__main__":
    unittest.main()
