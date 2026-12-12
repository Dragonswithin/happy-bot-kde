"""Tests for ``happy_bot.spoken_text.speakable``: a reply's Markdown read as natural sentences.

Each case is a piece of Markdown a chat model writes and the exact text the voice should receive, so a
regression shows which mark leaked through. The last test checks that ``read_aloud.Reader.start`` speaks
the cleaned text, not the Markdown.
"""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import read_aloud  # noqa: E402
from happy_bot.spoken_text import CODE_NOTE, speakable  # noqa: E402


class SpeakableTests(unittest.TestCase):
    def test_new_zealand_style_reply_reads_naturally(self) -> None:
        reply = ("## When fall happens in New Zealand\n"
                 "Because New Zealand is in the **Southern Hemisphere**, its seasons are *reversed*.\n\n"
                 "## What the season is like\n"
                 "- **The transition season:** Autumn is the bridge from summer to winter\n"
                 "- Wine harvest runs through `March` and April\n\n"
                 "See [the Wikipedia article](https://en.wikipedia.org/wiki/Autumn) or https://www.metservice.com/national.")
        self.assertEqual(speakable(reply),
                         "When fall happens in New Zealand.\n\n"
                         "Because New Zealand is in the Southern Hemisphere, its seasons are reversed.\n\n"
                         "What the season is like.\n\n"
                         "The transition season: Autumn is the bridge from summer to winter. "
                         "Wine harvest runs through March and April.\n\n"
                         "See the Wikipedia article or metservice.com.")

    def test_numbered_steps_keep_their_numbers(self) -> None:
        self.assertEqual(speakable("Do this:\n1. Open **Settings**\n2) Choose _Display_."),
                         "Do this: 1. Open Settings. 2. Choose Display.")

    def test_code_is_announced_not_spelled_out(self) -> None:
        reply = "Run this:\n```bash\nsudo pacman -Syu --noconfirm\n```\nThen restart."
        self.assertEqual(speakable(reply), f"Run this:\n\n{CODE_NOTE}\n\nThen restart.")
        self.assertEqual(speakable("Start:\n~~~\nunterminated *code"), f"Start:\n\n{CODE_NOTE}")

    def test_tables_quotes_and_rules(self) -> None:
        reply = "| Drive | Free |\n|---|---:|\n| `/` | 40 GB |\n\n---\n> **Note:** back up first"
        self.assertEqual(speakable(reply), "Drive, Free. /, 40 GB.\n\nNote: back up first")

    def test_words_and_symbols_that_are_not_markup_stay(self) -> None:
        self.assertEqual(speakable("Edit my_config_file and 2 * 3 = 6, not \\*bold\\*."),
                         "Edit my_config_file and 2 * 3 = 6, not *bold*.")
        self.assertEqual(speakable("Checked ~~old~~ new <b>value</b> ✓"), "Checked old new value ✓")

    def test_reader_speaks_the_cleaned_text(self) -> None:
        reader = read_aloud.Reader(Path("/nonexistent"))
        spoken, done = [], threading.Event()

        def piper(text, settings, stop, runtime):
            spoken.append(text)
            done.set()

        with mock.patch.object(read_aloud, "_piper", piper):
            reader.start("- **Bold** item", {"speech_engine": "piper"})
            self.assertTrue(done.wait(5))
        self.assertEqual(spoken, ["Bold item."])
        with self.assertRaises(ValueError):
            reader.start("   ", {"speech_engine": "piper"})


if __name__ == "__main__":
    unittest.main()
