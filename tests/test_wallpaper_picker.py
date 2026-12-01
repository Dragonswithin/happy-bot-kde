"""Tests for the chat's wallpaper picker: src/happy_bot/wallpaper_catalog.py, the ``wallpaper_choices`` tool and
its card (src/happy_bot/tools/appearance.py) and ``POST /wallpapers/set`` (src/happy_bot/wallpaper_routes.py).

The wallpaper folders are temporary ones (``XDG_DATA_HOME``, ``XDG_DATA_DIRS`` and the Pictures folder are
pointed at them), and Plasma is never called: the desktop's current wallpaper and ``set_wallpaper``'s
work are replaced, so nothing on the machine changes.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from happy_bot import wallpaper_catalog, wallpaper_routes
from happy_bot.tools import appearance


def package(root: Path, folder: str, name: str, sizes: list[str]) -> Path:
    images = root / folder / "contents" / "images"
    images.mkdir(parents=True)
    (root / folder / "metadata.json").write_text(json.dumps({"KPlugin": {"Name": name}}), encoding="utf-8")
    for size in sizes:
        (images / f"{size}.png").write_bytes(b"png")
    return root / folder


class WallpaperPickerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        system = self.tmp / "share" / "wallpapers"
        own = self.tmp / "home-share" / "wallpapers"
        pictures = self.tmp / "Pictures" / "Wallpapers"
        for folder in (system, own, pictures / "space"):
            folder.mkdir(parents=True)
        self.next = package(system, "Next", "Hanabi", ["1440x2960", "1920x1080", "5120x2880"])
        package(system, "Mountain", "Mountain", ["3840x2160"])
        self.own_copy = package(own, "Mountain", "My Mountain", ["1920x1080"])  # the user's copy wins
        (system / "loose_blue-feathers.png").write_bytes(b"png")
        (pictures / "space" / "Nebula.jpg").write_bytes(b"jpg")
        (pictures / "notes.txt").write_text("not a picture", encoding="utf-8")
        patches = [mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.tmp / "home-share"),
                                                "XDG_DATA_DIRS": str(self.tmp / "share")}),
                   mock.patch("happy_bot.pictures.pictures_folder", return_value=self.tmp / "Pictures" / "Happy Bot"),
                   mock.patch.object(appearance, "current_wallpaper", return_value={"image": str(self.next) + "/"})]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        wallpaper_catalog.clear_cache()
        self.addCleanup(wallpaper_catalog.clear_cache)

    def test_one_entry_per_wallpaper_named_and_previewed_sensibly(self) -> None:
        found = wallpaper_catalog.choices()
        self.assertEqual([item["name"] for item in found], ["Hanabi", "My Mountain", "loose blue feathers", "Nebula"])
        hanabi = found[0]
        self.assertEqual(hanabi["target"], str(self.next))  # the package, so Plasma picks the size per screen
        self.assertTrue(hanabi["preview"].endswith("1920x1080.png"))  # nearest full HD, not the largest
        self.assertTrue(hanabi["current"])
        self.assertEqual(found[1]["target"], str(self.own_copy))
        self.assertFalse(any(item["current"] for item in found[1:]))
        self.assertTrue(wallpaper_catalog.allowed(str(self.next) + "/"))
        self.assertFalse(wallpaper_catalog.allowed("/etc/passwd"))
        self.assertFalse(wallpaper_catalog.allowed(str(self.tmp / "Pictures" / "Wallpapers" / "notes.txt")))

    def test_the_tool_names_wallpapers_for_the_model_and_its_card_carries_the_pictures(self) -> None:
        text = appearance.wallpaper_choices({"query": "mountain"})
        listed = json.loads(text)
        self.assertEqual([item["name"] for item in listed["wallpapers"]], ["My Mountain"])
        self.assertNotIn(str(self.tmp), text)  # names only; no paths for the model to recite
        card = appearance.wallpaper_card(text)
        self.assertEqual(card["kind"], "wallpapers")
        self.assertEqual(card["wallpapers"][0]["target"], str(self.own_copy))
        self.assertIn("No wallpaper", appearance.wallpaper_choices({"query": "zebra"}))
        self.assertIsNone(appearance.wallpaper_card("not json"))

    def test_a_click_sets_only_a_listed_wallpaper_and_is_logged(self) -> None:
        runtime = self.tmp / "run"
        runtime.mkdir()
        server = SimpleNamespace(settings={"agent": {}}, runtime_dir=runtime)
        setter = mock.Mock(return_value="Wallpaper set.")
        # The registry runs the tool's own handler, so the tool is rebuilt around the stand-in.
        tool = next(t for t in appearance.appearance_tools() if t.name == "set_wallpaper")
        with mock.patch("happy_bot.tools.catalog.builtin_tools",
                        return_value=[tool.__class__(**{**tool.__dict__, "handler": setter})]):
            status, reply = wallpaper_routes.set_wallpaper(server, {}, {"target": "/etc/passwd"})
            self.assertEqual(status, 400)
            setter.assert_not_called()
            status, reply = wallpaper_routes.set_wallpaper(server, {}, {"target": str(self.next)})
        self.assertEqual((status, reply["ok"]), (200, True))
        setter.assert_called_once_with({"image": str(self.next)})
        logged = (runtime / "actions.jsonl").read_text(encoding="utf-8")
        self.assertIn("ran from the wallpaper picker", logged)

    def test_set_wallpaper_accepts_a_package_folder(self) -> None:
        with mock.patch.object(appearance, "run_checked") as run, \
                mock.patch.object(appearance.undo_journal, "record"):
            self.assertIn("Wallpaper set", appearance.set_wallpaper({"image": str(self.next)}))
        run.assert_called_once_with(["plasma-apply-wallpaperimage", str(self.next)])
        with self.assertRaises(appearance.ToolFailure):
            appearance.set_wallpaper({"image": str(self.tmp / "Pictures")})  # a plain folder is not a package


if __name__ == "__main__":
    unittest.main()
