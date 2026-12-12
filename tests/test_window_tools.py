"""Tests for ``happy_bot.tools.windows.close_window``'s report of what happened.

KWin is replaced by fakes: ``_run`` returns the described window, the
still-open script answers from a scripted sequence, and ``windows_of_process``
lists the application's other windows. The checks are that the reply says
"Closed" only once KWin no longer lists the window, and otherwise says it is
still open and names the prompt the application is showing.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import kwin_bridge  # noqa: E402
from happy_bot.tools import windows  # noqa: E402

WINDOW = {"id": "{abc}", "title": "Notes.txt", "app": "kate", "pid": 42, "x": 0, "y": 0,
          "width": 800, "height": 600, "screen": "DP-1"}
PROMPT = dict(WINDOW, id="{def}", title="Close Document — Kate", width=400, height=200)


class CloseWindowTests(unittest.TestCase):
    def close(self, still_open, others=()):
        bridge = mock.Mock()
        bridge.run.side_effect = still_open
        with mock.patch.object(windows, "_run", return_value={"window": WINDOW}) as run, \
                mock.patch.object(kwin_bridge, "shared", return_value=bridge), \
                mock.patch.object(windows, "windows_of_process", return_value=list(others)), \
                mock.patch.object(windows, "CLOSE_WAIT_SECONDS", 0.3), \
                mock.patch.object(windows, "_CLOSE_POLL_SECONDS", 0.01):
            reply = windows.close_window({"window": "Notes"})
        self.assertIn("closeWindow()", run.call_args[0][1])
        return reply, bridge

    def test_reports_closed_once_kwin_no_longer_lists_it(self) -> None:
        reply, bridge = self.close([True, True, False])
        self.assertTrue(reply.startswith("Closed: id {abc}"))
        self.assertEqual(bridge.run.call_count, 3)
        self.assertIn('"{abc}"', bridge.run.call_args[0][0])

    def test_reports_still_open_and_names_the_prompt(self) -> None:
        reply, _ = self.close(lambda script: True, others=[WINDOW, PROMPT])
        self.assertTrue(reply.startswith("Still open after asking it to close"))
        self.assertIn("unsaved work", reply)
        self.assertIn("It is showing:\nid {def}", reply)
        self.assertNotIn("Closed:", reply)

    def test_unreachable_kwin_is_not_reported_as_closed(self) -> None:
        reply, _ = self.close(kwin_bridge.KWinUnavailable("gone"))
        self.assertTrue(reply.startswith("Still open"))
        self.assertNotIn("It is showing", reply)


if __name__ == "__main__":
    unittest.main()
