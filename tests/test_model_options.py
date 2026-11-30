"""What a model's own settings send with each request (providers/): its thinking level, "off" included,
and its longest reply, for OpenAI-compatible services and OpenAI's Responses API, and a service that
refuses the thinking field is asked again without it. The services are faked; nothing is sent."""

from __future__ import annotations

import io
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot.providers import create_provider, openai_compatible, openai_responses  # noqa: E402

CHAT = b'data: {"choices":[{"delta":{"content":"Hi."}}]}\n\ndata: [DONE]\n\n'
RESPONSES = b'data: {"type":"response.output_text.delta","delta":"Hi."}\n\ndata: {"type":"response.completed","response":{"output":[]}}\n\n'


def sent_bodies(model, module, stream, refuse=None, no_thinking=False):
    sent = []

    def fake(request, timeout):
        body = json.loads(request.data)
        sent.append(body)
        if refuse and refuse in body:
            raise module.HTTPError(request.full_url, 400, "unknown field", {}, io.BytesIO(b"{}"))
        return io.BytesIO(stream)

    provider = create_provider(model, no_thinking=no_thinking)
    with mock.patch.object(module, "urlopen", side_effect=fake):
        list(provider.stream([], [], threading.Event()))
    return sent


class ModelOptionsTest(unittest.TestCase):
    local = {"provider": "openai_compatible", "base_url": "http://127.0.0.1:59691/v1", "model": "qwen"}
    online = {"provider": "openai_compatible", "base_url": "https://api.example.com/v1", "model": "m"}

    def test_thinking_off_and_a_reply_limit_on_a_local_model(self):
        body = sent_bodies({**self.local, "thinking": "off", "max_reply_tokens": 2048}, openai_compatible, CHAT)[0]
        self.assertEqual(body["reasoning_effort"], "none")  # Ollama's off
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})  # llama.cpp's and vLLM's
        self.assertEqual(body["max_tokens"], 2048)

    def test_a_level_on_an_online_model_and_nothing_when_unset(self):
        body = sent_bodies({**self.online, "thinking": "high"}, openai_compatible, CHAT)[0]
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertNotIn("chat_template_kwargs", body)
        plain = sent_bodies(self.online, openai_compatible, CHAT)[0]
        self.assertFalse({"reasoning_effort", "max_tokens", "chat_template_kwargs"} & set(plain))
        # A short task turns thinking off only where it is private.
        quick = sent_bodies(self.online, openai_compatible, CHAT, no_thinking=True)[0]
        self.assertNotIn("reasoning_effort", quick)
        self.assertEqual(sent_bodies(self.local, openai_compatible, CHAT, no_thinking=True)[0]["reasoning_effort"], "none")

    def test_a_service_that_refuses_the_thinking_field_is_asked_again_without_it(self):
        sent = sent_bodies({**self.online, "thinking": "low"}, openai_compatible, CHAT, refuse="reasoning_effort")
        self.assertEqual(["reasoning_effort" in body for body in sent], [True, False])

    def test_the_responses_api_gets_its_own_fields(self):
        model = {"provider": "openai_responses", "base_url": "https://api.openai.com/v1", "model": "gpt",
                 "thinking": "off", "max_reply_tokens": 1000}
        sent = sent_bodies(model, openai_responses, RESPONSES)
        self.assertEqual((sent[0]["reasoning"], sent[0]["max_output_tokens"]), ({"effort": "none"}, 1000))
        refused = sent_bodies(model, openai_responses, RESPONSES, refuse="reasoning")
        self.assertEqual(["reasoning" in body for body in refused], [True, False])


if __name__ == "__main__":
    unittest.main()
