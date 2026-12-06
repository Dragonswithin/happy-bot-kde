"""Tools that must tell the truth on a desktop that lacks a piece: Klipper, an audio output, an editor, gvfs.

Found by the acceptance gate's guest (2026-12-06), a plain Plasma install: ``desktop_context.clipboard_context``
reads with ``wl-paste`` when Klipper is not on the bus, as ``set_clipboard`` writes with ``wl-copy``;
``get_volume`` says there is no output instead of "Volume None%"; ``open_in_editor`` reports that no
application took the file instead of "Opened"; ``restore_from_trash`` moves the file back out of the home
trash by hand when ``gio`` cannot restore. Programs and the bus are patched; nothing outside a temporary
folder is touched.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).resolve().parent)]
import isolation  # noqa: F401
from happy_bot import desktop_context
from happy_bot.tools import developer, documents, system
from happy_bot.tools.registry import ToolFailure

NO_KLIPPER = {"ok": False, "stdout": "", "stderr": "Service 'org.kde.klipper' does not exist."}


class ClipboardTests(unittest.TestCase):
    def test_without_klipper_the_clipboard_is_read_with_wl_paste(self):
        with patch.object(desktop_context, "qdbus_call", return_value=NO_KLIPPER), \
                patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}), \
                patch.object(desktop_context, "wayland_clipboard_text", return_value="Ferry gate B-17\n"):
            self.assertEqual(desktop_context.clipboard_context(),
                             {"available": True, "source": "wl-paste", "text": "Ferry gate B-17", "error": ""})
        with patch.object(desktop_context, "qdbus_call", return_value=NO_KLIPPER), \
                patch.dict(os.environ, {"WAYLAND_DISPLAY": ""}):
            self.assertIn("does not exist", desktop_context.clipboard_context()["error"])
        with patch.object(desktop_context, "qdbus_call", return_value=NO_KLIPPER), \
                patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}), \
                patch.object(desktop_context, "wayland_clipboard_text", return_value=None):
            self.assertIn("does not exist", desktop_context.clipboard_context()["error"])


class VolumeTests(unittest.TestCase):
    def test_no_output_is_said_and_not_none_percent(self):
        with patch.object(system, "volume_state", return_value=(None, False)), \
                self.assertRaisesRegex(ToolFailure, "no audio output"):
            system.get_volume({})
        with patch.object(system, "volume_state", return_value=(30, True)):
            self.assertEqual(system.get_volume({}), "Volume 30%, muted")


class EditorTests(unittest.TestCase):
    def test_a_file_no_application_takes_is_not_reported_opened(self):
        with tempfile.NamedTemporaryFile(suffix=".xyz") as file:
            which = lambda name: "/usr/bin/xdg-open" if name == "xdg-open" else None  # noqa: E731
            failed = subprocess.CompletedProcess([], 4, b"", b"xdg-open: no method available for opening")
            with patch.object(developer.shutil, "which", side_effect=which), \
                    patch.object(developer.subprocess, "run", return_value=failed), \
                    self.assertRaisesRegex(ToolFailure, "no application could open .*no method available"):
                developer.open_in_editor({"path": file.name})
            with patch.object(developer.shutil, "which", side_effect=which), \
                    patch.object(developer.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", b"")):
                self.assertEqual(developer.open_in_editor({"path": file.name}), f"Opened {file.name}.")
            with patch.object(developer.shutil, "which", return_value=None), \
                    self.assertRaisesRegex(ToolFailure, "no editor is installed"):
                developer.open_in_editor({"path": file.name})


class TrashTests(unittest.TestCase):
    def test_restore_without_gvfs_moves_the_file_back_from_the_home_trash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trash = root / "data" / "Trash"
            (trash / "files").mkdir(parents=True)
            (trash / "info").mkdir()
            (trash / "files" / "draft 2.txt").write_text("words")
            (trash / "info" / "draft 2.txt.trashinfo").write_text("[Trash Info]\n")
            original = str(root / "Documents" / "draft.txt")
            unsupported = ToolFailure("gio: trash:///draft%202.txt: Operation not supported")
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}), \
                    patch.object(documents, "_trash_items", return_value=[("trash:///draft%202.txt", original)]), \
                    patch.object(documents, "run_checked", side_effect=unsupported):
                self.assertEqual(documents.restore_from_trash({"original_path": original}), f"Restored {original}.")
            self.assertEqual(Path(original).read_text(), "words")
            self.assertFalse((trash / "info" / "draft 2.txt.trashinfo").exists())
            # Another failure, or an entry that is not in the home trash, is still reported.
            Path(original).unlink()
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}), \
                    patch.object(documents, "_trash_items", return_value=[("trash:///gone.txt", original)]), \
                    patch.object(documents, "run_checked", side_effect=unsupported), \
                    self.assertRaisesRegex(ToolFailure, "not supported"):
                documents.restore_from_trash({"original_path": original})


if __name__ == "__main__":
    unittest.main()
