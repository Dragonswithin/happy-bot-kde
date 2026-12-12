"""Tests for renaming or moving several files at once: ``tools/rename_list.py`` and the gate's backstop.

``rename_paths`` runs for real in a temporary folder: a list of two or more renames is ``danger`` (always
asks), its approval summary lists the old and new names, every problem with the list is found before
anything moves, and a move that fails part way reports what was renamed. ``permissions.repeated_move`` makes
the second ``move_path`` of one request ask, for a model that renames one file at a time.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot.permissions import repeated_move  # noqa: E402
from happy_bot.tools import rename_list  # noqa: E402
from happy_bot.tools.registry import RISK_CHANGE, RISK_DANGER, ToolFailure  # noqa: E402


class RenamePathsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
        for name in ("Screenshot_1.png", "Screenshot_2.png", "Screenshot_3.png"):
            (self.folder / name).write_text(name, encoding="utf-8")

    def renames(self, *pairs):
        return {"renames": [{"source": str(self.folder / old), "destination": str(self.folder / new)} for old, new in pairs]}

    def test_a_list_asks_and_shows_every_name(self) -> None:
        arguments = self.renames(("Screenshot_1.png", "2026-11-03.png"), ("Screenshot_2.png", "2026-11-17.png"))
        self.assertEqual(rename_list.classify_renames(arguments), (RISK_DANGER, "renames or moves 2 files at once"))
        self.assertEqual(rename_list.summarize_renames(arguments),
                         f"Rename 2 files in {self.folder}:\nScreenshot_1.png → 2026-11-03.png\n"
                         "Screenshot_2.png → 2026-11-17.png")
        result = rename_list.rename_paths(arguments)
        self.assertIn("Renamed 2 files", result)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                         ["2026-11-03.png", "2026-11-17.png", "Screenshot_3.png"])

    def test_one_rename_is_an_ordinary_change_and_long_lists_are_shortened(self) -> None:
        self.assertEqual(rename_list.classify_renames(self.renames(("Screenshot_1.png", "a.png"))), (RISK_CHANGE, ""))
        many = {"renames": [{"source": str(self.folder / f"f{n}"), "destination": str(self.folder / f"g{n}")} for n in range(7)]}
        lines = rename_list.summarize_renames(many).splitlines()
        self.assertEqual(len(lines), 1 + rename_list.CARD_RENAMES + 1)
        self.assertEqual(lines[-1], "…and 3 more")

    def test_problems_with_the_list_are_found_before_anything_moves(self) -> None:
        (self.folder / "taken.png").write_text("x", encoding="utf-8")
        for pairs, problem in (
                ((("Screenshot_1.png", "same.png"), ("Screenshot_2.png", "same.png")), "both become"),
                ((("Screenshot_1.png", "Screenshot_2.png"), ("Screenshot_2.png", "x.png")), "two steps"),
                ((("Screenshot_1.png", "x.png"), ("Screenshot_1.png", "y.png")), "listed twice"),
                ((("Screenshot_1.png", "x.png"), ("missing.png", "y.png")), "does not exist"),
                ((("Screenshot_1.png", "x.png"), ("Screenshot_2.png", "taken.png")), "already exists")):
            with self.subTest(problem=problem):
                with self.assertRaisesRegex(ToolFailure, problem):
                    rename_list.check_renames(self.renames(*pairs))
                self.assertTrue((self.folder / "Screenshot_1.png").exists())

    def test_a_failure_part_way_says_what_was_renamed(self) -> None:
        arguments = self.renames(("Screenshot_1.png", "a.png"), ("Screenshot_2.png", "b.png"))
        real = rename_list._transfer
        calls = []

        def second_fails(arguments, move):
            calls.append(arguments)
            if len(calls) == 2:
                raise ToolFailure("disk full")
            return real(arguments, move=move)

        with mock.patch.object(rename_list, "_transfer", second_fails):
            with self.assertRaisesRegex(ToolFailure, r"stopped at Screenshot_2.png: .*disk full.*Screenshot_1.png → a.png"):
                rename_list.rename_paths(arguments)


class OneAtATimeMoveTests(unittest.TestCase):
    def test_the_second_move_of_a_request_asks(self) -> None:
        self.assertEqual(repeated_move("move_path", RISK_CHANGE, "", 0), (RISK_CHANGE, ""))
        risk, reason = repeated_move("move_path", RISK_CHANGE, "", 1)
        self.assertEqual(risk, RISK_DANGER)
        self.assertIn("move number 2", reason)
        self.assertIn("rename_paths shows the whole list first", reason)
        self.assertEqual(repeated_move("copy_path", RISK_CHANGE, "", 3), (RISK_CHANGE, ""))
        self.assertEqual(repeated_move("move_path", RISK_DANGER, "replaces a file", 1), (RISK_DANGER, "replaces a file"))


if __name__ == "__main__":
    unittest.main()
