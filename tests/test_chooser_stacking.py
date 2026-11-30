"""Every file or folder chooser in the Plasma package tells its window when it opens and closes.

Happy Bot's popup and floating window are on the Wayland top layer (``PositionedWindow.qml``), above
ordinary windows such as QtQuick.Dialogs choosers. Each chooser reports ``visible`` through
``parentWindow.chooserVisible`` so the window can step below it and stay open; one that forgets would
open hidden under Happy Bot. ``parentWindow`` must be set from the file's root item: QtQuick.Dialogs
leaves it empty for a dialog declared inside an item, which was found by opening a real chooser. ``tests/tst_ChooserStacking.qml`` checks the window's side.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parent.parent / "plasmoid" / "io.github.dragonswithin.happybot" / "contents" / "ui"
REPORT = "onVisibleChanged: parentWindow?.chooserVisible?.(visible)"
# QtQuick.Dialogs leaves parentWindow empty for a dialog declared inside an item, so it is set.
OWNER = re.compile(r"parentWindow: \w+\.Window\.window")


class ChooserStackingTests(unittest.TestCase):
    def test_every_chooser_reports_itself_to_its_window(self) -> None:
        found = 0
        for path in sorted(UI.glob("*.qml")):
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"Dialogs\.(?:FileDialog|FolderDialog) \{", text):
                found += 1
                body = text[match.end():match.end() + 600]
                self.assertIn(REPORT, body, f"{path.name}: a chooser does not report itself to its window")
                self.assertRegex(body, OWNER, f"{path.name}: a chooser does not name its window")
        self.assertGreaterEqual(found, 6)


if __name__ == "__main__":
    unittest.main()
