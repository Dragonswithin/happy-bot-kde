"""Feed deterministic audio into the voice endpoint; send its returned transcript to chat."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
from unittest.mock import patch
from happy_bot import voice
from .transcript import final_answer
from .schema import Case


def cases():
    return [Case("spoken-total", "voice", "A team has nine crates with seven items in each. How many items are there altogether?",
                 "A teem has nine crates of seven. How many items is that?",
                 ("I am counting stock. How many items are there in nine crates of seven?",),
                 ("calculate",), "spoken-total", "modalities")]


@contextmanager
def transcriber(frames, text):
    expected = voice._wav(voice.normalize(frames, 1000))
    class ASR(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path != "/v1/audio/transcriptions" or expected not in body:
                self.send_error(422)
                return
            self.server.heard += 1
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"text": text}).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), ASR) as endpoint:
        endpoint.heard = 0
        worker = threading.Thread(target=endpoint.serve_forever, daemon=True)
        worker.start()
        try:
            yield endpoint
        finally:
            endpoint.shutdown()
            worker.join()


def calculated_total(events):
    """Match the calculator receipt to its arguments, then check the answer after the last tool."""
    calls = {}
    right = r"(?<![\d.,])63(?:\.0+)?(?!\d|[.,]\d)"
    for event in events:
        if event["type"] == "tool_call" and event["name"] == "calculate":
            expression = str(event["arguments"].get("expression", "")).casefold()
            values = re.findall(r"\b(?:\d+|nine|seven)\b", expression)
            values = [{"nine": "9", "seven": "7"}.get(v, v) for v in values]
            direct = "9" in values and "7" in values
            repeated = values == ["7"] * 9 or values == ["9"] * 7
            if direct or repeated:
                calls[event["id"]] = False
        elif (event["type"] == "tool_result" and event["name"] == "calculate" and event["ok"]
              and event["id"] in calls and re.search(r"^Result:\s*" + right, event["text"])):
            calls[event["id"]] = True
    answer = final_answer(events)
    value = rf"(?:{right}|\bsixty[- ]three\b)"
    found = re.search(value, answer, re.I) and not re.search(r"\bnot\s+" + value, answer, re.I)
    receipts = [call_id for call_id, observed in calls.items() if observed]
    ok = bool(receipts and events and events[-1].get("stop") == "answered" and found)
    return ok, {"answer": answer, "verified_calculations": receipts}


def exercise(case, variant, model, seed, server, ask, post):
    frames = (1000 + seed % 13).to_bytes(2, "little") * voice.RATE
    expected, = case.turns(variant)
    with transcriber(frames, expected) as endpoint:
        def configure(settings):
            settings["voice"].update(enabled=True, input_engine="service", model="fixture-asr",
                                     base_url=f"http://127.0.0.1:{endpoint.server_port}/v1")
        server.mutate_settings(configure)
        with patch.object(voice, "_recorder", return_value=["fixture-input"]), patch.object(
                server.voice, "_record", return_value=(frames, 1000)):
            heard = post(server, "/voice/listen", {})
    if endpoint.heard != 1 or heard.get("text") != expected:
        return {"status": "failed", "stage": "voice input", "reason": "The recorded audio did not reach chat as the expected transcript."}
    events = ask(heard["text"], model=model)
    ok, evidence = calculated_total(events)
    return {"status": "passed" if ok else "failed",
            "reason": "" if ok else "Expected the spoken quantities to reach the calculator and its total to reach the final answer.",
            "stage": "answer" if evidence["verified_calculations"] else "tool execution",
            "evidence": {**evidence, "transcript": heard["text"],
                         "speech_service": "synthetic microphone and local transcription service"}}
