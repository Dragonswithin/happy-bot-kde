"""Tests for answerParts.js, which splits an answer into text, code blocks and file lists for the popup.

The module is plain JavaScript with a QML ``.pragma library`` line; the test strips that line and
runs it in Node, so it checks the same file the applet loads. Skipped when Node is not installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

MODULE = (Path(__file__).resolve().parent.parent
          / "plasmoid/io.github.dragonswithin.happybot/contents/ui/answerParts.js")


def evaluate(function: str, *arguments: str):
    source = MODULE.read_text(encoding="utf-8").replace(".pragma library", "")
    script = source + f"\nprocess.stdout.write(JSON.stringify({function}(...{json.dumps(arguments)})));"
    completed = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20, check=True)
    return json.loads(completed.stdout)


def split(markdown: str, home: str = "/home/u") -> list[dict]:
    return evaluate("split", markdown, home)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AnswerPartsTests(unittest.TestCase):
    def test_terminal_wrappers_keep_distinct_text_and_only_drop_real_duplicates(self) -> None:
        original = "The package was removed."
        for tag in ("answer", "response"):
            for summary, expected in ((original, original), ("Two dependencies remain.", original + "\n\nTwo dependencies remain.")):
                raw = f"{original}\n\n<{tag}>\n{summary}\n</{tag}>"
                self.assertEqual(evaluate("presentation", raw, "Remove the package."),
                                 {"markdown": expected, "speech": expected})
        self.assertEqual(evaluate("presentation", "<answer>\nNothing attached.\n</an", "")["markdown"], "Nothing attached.")
        self.assertEqual(evaluate("presentation", "<answer>\nThe result is", "")["markdown"], "The result is")

    def test_code_examples_inline_literals_and_nonterminal_tags_are_untouched(self) -> None:
        for raw in ("Use `<answer>` here.", "~~~xml\n\n<answer>\nYes\n</answer>\n~~~",
                    "Example:\n\n<answer>\nYes\n</answer>\nDifferent paragraph.",
                    "    <answer>\n    Yes\n    </answer>"):
            self.assertEqual(evaluate("presentation", raw, "Show XML."), {"markdown": raw, "speech": raw})
        for raw in ("<response>\n<item>Done.</item>\n</response>", "<answer>Ready.</answer>"):
            presentation = evaluate("presentation", raw, "Return literal XML.")
            self.assertEqual(presentation["speech"], raw)
            self.assertEqual(split(presentation["markdown"]), [{"kind": "code", "language": "xml", "code": raw}])

    def test_code_blocks_are_separate_parts_with_their_language(self) -> None:
        parts = split("Run this:\n\n```bash\nsudo pacman -Syu\n```\nThen reboot.")
        self.assertEqual([part["kind"] for part in parts], ["text", "code", "text"])
        self.assertEqual((parts[1]["language"], parts[1]["code"]), ("bash", "sudo pacman -Syu"))

    def test_an_unclosed_fence_while_streaming_runs_to_the_end(self) -> None:
        parts = split("~~~\nline one\nline two")
        self.assertEqual(parts, [{"kind": "code", "language": "", "code": "line one\nline two"}])

    def test_two_or_more_path_lines_become_a_file_list(self) -> None:
        parts = split("I found:\n- `~/Documents/tax.pdf`\n- /home/u/Pictures/cat.png\n\nWant more?")
        self.assertEqual(parts[1], {"kind": "files", "paths": ["/home/u/Documents/tax.pdf", "/home/u/Pictures/cat.png"]})
        self.assertEqual(parts[2]["kind"], "text")

    def test_a_single_path_or_a_url_stays_in_the_text(self) -> None:
        self.assertEqual([part["kind"] for part in split("It is at /etc/hosts.\nSee https://example.org/a")], ["text"])
        self.assertEqual([part["kind"] for part in split("/etc/hosts\nhttps://example.org/a")], ["text"])


if __name__ == "__main__":
    unittest.main()
