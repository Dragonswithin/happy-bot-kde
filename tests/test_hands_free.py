"""Tests for hands-free (hands_free.py, wake_word.py, hands_free_routes.py) with the microphone, the wake
word worker, the assistant and the speech all faked.

The listener ignores a wake while a conversation runs or Happy Bot speaks, and for a moment after one. A
conversation listens, asks, speaks and listens again for a follow-up in the same conversation, until the
user says nothing or "stop"; an action needing approval is declined and the spoken answer says so.
``apply`` runs the listener exactly while the setting is on and it is installed. Switching on needs
voice typing, installs in the background and then saves the setting. A model archive with a path
outside its folder is refused.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import hands_free, hands_free_routes, settings as settings_store, wake_word  # noqa: E402
from happy_bot.feature_runtime import SetupError  # noqa: E402


class Listener(unittest.TestCase):
    def test_wakes_are_ignored_while_busy_and_just_after_one(self):
        woken, busy, now = [], [False], [100.0]
        listener = wake_word.WakeListener(lambda: woken.append(now[0]), lambda: busy[0], clock=lambda: now[0])
        self.assertTrue(listener.heard("wake\n"))
        now[0] += 1
        self.assertFalse(listener.heard("wake\n"))  # within REARM_SECONDS
        now[0] += wake_word.REARM_SECONDS
        busy[0] = True
        self.assertFalse(listener.heard("wake\n"))
        busy[0] = False
        self.assertFalse(listener.heard("something else\n"))
        self.assertTrue(listener.heard("wake\n"))
        self.assertEqual(len(woken), 2)

    def test_a_model_archive_reaching_outside_is_refused(self):
        folder = Path(tempfile.mkdtemp())

        def download(url, target, size, sha256):
            target.parent.mkdir(parents=True, exist_ok=True)  # as feature_runtime.download does
            with zipfile.ZipFile(target, "w") as bundle:
                bundle.writestr("../evil.txt", "x")

        with mock.patch.object(wake_word.feature_runtime, "folder", return_value=folder), \
                mock.patch.object(wake_word.feature_runtime, "install_python_package"), \
                mock.patch.object(wake_word.feature_runtime, "download", side_effect=download):
            with self.assertRaisesRegex(SetupError, "not what was expected"):
                wake_word.install()
        self.assertFalse((folder / "evil.txt").exists())


class Stream:
    def __init__(self, events):
        self.lines = [f"data: {json.dumps(event)}\n".encode() for event in events]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self.lines)


def fake_server(heard):
    spoken, declined = [], []
    reader = SimpleNamespace(result={"playing": False}, stop=lambda job=None: None,
                             start=lambda text, voice: spoken.append(text) or "job", status=lambda job: {"playing": False})
    voice = SimpleNamespace(listen=lambda voice, local_only, ui: {"text": heard.pop(0) if heard else ""},
                            stop=lambda discard=False: True)
    server = SimpleNamespace(settings={"voice": {"hands_free": True}, "agent": {"local_only": False}, "ui": {}},
                             reader=reader, voice=voice, state=SimpleNamespace(host="127.0.0.1", port=1),
                             auth_token="t", approvals=SimpleNamespace(resolve=lambda ident, decision: declined.append(ident)))
    return server, spoken, declined


class Conversation(unittest.TestCase):
    def test_two_questions_in_a_row_then_silence(self):
        server, spoken, declined = fake_server(["what time is it", "and tomorrow's weather?", ""])
        asked = []

        def opener(request, timeout):
            body = json.loads(request.data)
            asked.append((body["message"], body["conversation_id"]))
            events = [{"type": "start", "conversation_id": "c1"}, {"type": "text_delta", "text": f"Answer {len(asked)}."}]
            if len(asked) == 2:
                events.append({"type": "approval_required", "id": "a9"})
            return Stream(events + [{"type": "done"}])

        with mock.patch.object(hands_free, "urlopen", side_effect=opener):
            said = hands_free.HandsFree(server).converse()
        self.assertEqual(said, ["what time is it", "and tomorrow's weather?"])
        self.assertEqual(asked, [("what time is it", ""), ("and tomorrow's weather?", "c1")])
        self.assertEqual(spoken[0], "Answer 1.")
        self.assertTrue(spoken[1].startswith("Answer 2. One step needed your approval"))
        self.assertEqual(declined, ["a9"])

    def test_stop_ends_it(self):
        server, spoken, _declined = fake_server(["Stop."])
        with mock.patch.object(hands_free, "urlopen") as opener:
            self.assertEqual(hands_free.HandsFree(server).converse(), [])
        opener.assert_not_called()
        self.assertEqual(spoken, [])

    def test_the_listener_runs_only_while_on_and_installed(self):
        server, _spoken, _declined = fake_server([])
        made = []

        class FakeListener:
            def __init__(self, on_wake, paused):
                self.stopped = False
                made.append(self)

            def start(self):
                pass

            def stop(self):
                self.stopped = True

        manager = hands_free.HandsFree(server, FakeListener)
        with mock.patch.object(hands_free.wake_word, "ready", return_value=False):
            manager.apply()
        self.assertFalse(manager.listening)
        with mock.patch.object(hands_free.wake_word, "ready", return_value=True):
            manager.apply()
            manager.apply()
            self.assertEqual(len(made), 1)
            server.settings["voice"]["hands_free"] = False
            manager.apply()
        self.assertTrue(made[0].stopped)
        self.assertFalse(manager.listening)


class Routes(unittest.TestCase):
    def test_switching_on_needs_voice_typing_then_installs_and_saves(self):
        stored = settings_store.validate_settings({})
        applied = []
        server = SimpleNamespace(settings=stored, mutate_settings=lambda change: change(stored),
                                 hands_free=SimpleNamespace(apply=lambda: applied.append(True), listening=False,
                                                            talking=False, problem="", stop=lambda: None),
                                 hands_free_job=hands_free_routes.HandsFreeJob())
        status, reply = hands_free_routes.switch(server, {}, {"on": True})
        self.assertEqual((status, "voice typing" in reply["error"]), (400, True))
        stored["voice"]["enabled"] = True
        with mock.patch.object(hands_free_routes.wake_word, "install"):
            server.hands_free_job.start(server, lambda progress: progress("Installing"))
            deadline = time.monotonic() + 5
            while server.hands_free_job.status()["state"] == "working" and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(server.hands_free_job.status()["state"], "done")
        self.assertTrue(stored["voice"]["hands_free"])
        self.assertTrue(applied)
        hands_free_routes.switch(server, {}, {"on": False})
        self.assertFalse(stored["voice"]["hands_free"])


if __name__ == "__main__":
    unittest.main()
