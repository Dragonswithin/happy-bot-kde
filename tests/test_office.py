"""Office suites and office files: src/happy_bot/office_apps.py, office_files.py, office_slides.py, office_craft.py,
office_routes.py and tools/office_tools.py.

Programs, Flatpaks and the Craft command lines are faked unless a test says otherwise; files are written to a
temporary folder. Each written file is opened as a zip and every XML part parsed; when the Craft apps are
installed (``gridcraft-cli``, ``wordcraft-cli``, ``deckcraft-cli``), the files are also read back with them, so a
file a real office app cannot read fails here. Covered: the setting, detection and opening (a Flatpak gets the file
through file forwarding), install commands (Flathub, Craft bundles, none for Nextcloud), the writers' checks,
the tools' file naming (never replacing a file), undo, the Craft path and its fallback, and the install job."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import (office_apps, office_craft, office_files, office_routes, office_slides,  # noqa: E402
                       undo_journal)
from happy_bot.conversations import Conversation  # noqa: E402
from happy_bot.tools import office_tools, project_workspace  # noqa: E402
from happy_bot.tools.registry import ToolFailure, ToolRegistry  # noqa: E402

ROWS = [["Month", "High", "Low"], ["Jan", 12, 3], ["Feb", 14.5, 4], ["Mar", 17, None]]
# The first bytes of a picture, enough for its size: a 1600 x 900 PNG, a 600 x 900 JPEG and a 40 x 20 GIF.
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (1600).to_bytes(4, "big") + (900).to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"
JPEG = (b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08" + (900).to_bytes(2, "big") + (600).to_bytes(2, "big")
        + b"\x03" + b"\x00" * 12)
GIF = b"GIF89a" + (40).to_bytes(2, "little") + (20).to_bytes(2, "little") + b"\x00" * 6


def parts(path: Path) -> dict[str, ElementTree.Element]:
    with zipfile.ZipFile(path) as archive:
        return {name: ElementTree.fromstring(archive.read(name)) for name in archive.namelist()
                if name.endswith((".xml", ".rels"))}  # pictures are not XML


class FolderCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)


class SuiteTest(unittest.TestCase):
    def test_the_setting_accepts_only_known_suites(self):
        self.assertEqual(office_apps.validate_office({}), {"suite": ""})
        self.assertEqual(office_apps.validate_office({"suite": "craft"}), {"suite": "craft"})
        for wrong in ({"suite": "msoffice"}, {"suite": 3}, {"other": 1}, []):
            with self.assertRaises(office_apps.OfficeError):
                office_apps.validate_office(wrong)

    def test_suites_are_found_as_programs_or_flatpaks_and_files_open_in_them(self):
        programs = {"gridcraft": "/usr/bin/gridcraft"}
        with mock.patch.object(office_apps.shutil, "which", side_effect=lambda name: programs.get(name)):
            found = {item["id"]: item for item in office_apps.installed({"org.libreoffice.LibreOffice"})}
            self.assertEqual((found["craft"]["kinds"], found["craft"]["complete"]), (["spreadsheets"], False))
            self.assertTrue(found["libreoffice"]["complete"])
            self.assertFalse(found["onlyoffice"]["installed"])
            self.assertEqual(office_apps.open_command("craft", "spreadsheets", "/d/a.xlsx", set()),
                             ["/usr/bin/gridcraft", "/d/a.xlsx"])
            self.assertEqual(office_apps.open_command("libreoffice", "documents", "/d/a.docx", {"org.libreoffice.LibreOffice"}),
                             ["flatpak", "run", "--file-forwarding", "org.libreoffice.LibreOffice", "@@", "/d/a.docx", "@@"])
            self.assertEqual(office_apps.open_command("craft", "documents", "/d/a.docx", set()), [])

    def test_install_commands_are_per_user(self):
        self.assertEqual(office_apps.install_command("onlyoffice"), "flatpak install --user -y flathub org.onlyoffice.desktopeditors")
        self.assertEqual(office_apps.install_command("nextcloud"), "")  # its download page instead
        craft = office_apps.install_command("craft")
        for app in ("wordcraft", "gridcraft", "deckcraft"):
            self.assertIn(f'flatpak install --user -y "$work/{app}.flatpak"', craft)
        self.assertNotIn("sudo", craft)
        if shutil.which("bash"):
            self.assertEqual(subprocess.run(["bash", "-n"], input=craft, text=True, check=False).returncode, 0)


class FileTest(FolderCase):
    def test_a_spreadsheet_with_a_chart_is_well_formed(self):
        path = self.folder / "t.xlsx"
        self.assertEqual(office_files.write_xlsx(path, "Ken's <temps>", ROWS, {"type": "line", "title": "Temps & more"}),
                         {"rows": 4, "columns": 3, "chart": 2})
        found = parts(path)
        self.assertIn("xl/charts/chart1.xml", found)
        formulas = [element.text for element in found["xl/charts/chart1.xml"].iter() if element.tag.endswith("}f")]
        self.assertIn("'Ken''s <temps>'!$B$2:$B$4", formulas)  # quoted, the quote doubled
        self.assertEqual(found["xl/workbook.xml"][0][0].get("name"), "Ken's <temps>")
        self.assertEqual(office_files._sheet_name("a/b:c[d]"), "a b c d")  # characters a sheet name cannot hold
        office_files.write_xlsx(self.folder / "plain.xlsx", "", [["a"]])
        self.assertNotIn("xl/charts/chart1.xml", parts(self.folder / "plain.xlsx"))

    def test_bad_spreadsheets_are_refused_and_nothing_is_left(self):
        for rows, chart, message in (([], None, "rows must be"), ([["a", "b"], ["x", "y"]], {"type": "line"}, "column of numbers"),
                                     (ROWS, {"type": "radar"}, "chart type"), ([["a"]], {"type": "pie"}, "header row")):
            with self.subTest(message=message), self.assertRaisesRegex(office_files.OfficeFileError, message):
                office_files.write_xlsx(self.folder / "bad.xlsx", "S", rows, chart)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_folder_that_cannot_be_written_is_the_tools_own_refusal(self):
        # The writers let the system's error out; the model then read "The tool failed unexpectedly".
        denied = PermissionError(13, "Permission denied")
        calls = {"create_document": {"title": "Mooring", "text": "Tie the stern line", "folder": str(self.folder)},
                 "create_spreadsheet": {"title": "Seeds", "rows": [["Variety"], ["Pea"]], "folder": str(self.folder)},
                 "create_presentation": {"title": "Harbors", "slides": [{"title": "East Pier"}], "folder": str(self.folder)}}
        with mock.patch.object(office_files, "save_zip", side_effect=denied), \
                mock.patch.object(office_slides, "save_zip", side_effect=denied), \
                mock.patch.object(office_tools, "_suite", return_value=""):
            for name, arguments in calls.items():
                with self.subTest(tool=name), self.assertRaisesRegex(ToolFailure, "could not write .*: Permission denied"):
                    getattr(office_tools, name)({**arguments, "open": False})
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_document_and_a_presentation_are_well_formed(self):
        office_files.write_docx(self.folder / "d.docx", "# Title\n\nSome **bold** <text> & *more*.\n\n- one\n1. two\n\n"
                                "| A | B |\n|---|---|\n| 1 | 2 |\n")
        body = parts(self.folder / "d.docx")["word/document.xml"]
        words = "".join(element.text or "" for element in body.iter() if element.tag.endswith("}t"))
        self.assertIn("Some bold <text> & more.", words)
        self.assertEqual(sum(1 for element in body.iter() if element.tag.endswith("}tbl")), 1)
        office_slides.write_pptx(self.folder / "s.pptx", [{"title": "Hello", "points": ["sub"]},
                                                          {"title": "Two", "points": ["a", "b & <c>"]}])
        found = parts(self.folder / "s.pptx")
        self.assertIn("ppt/slides/slide2.xml", found)
        with self.assertRaises(office_files.OfficeFileError):
            office_slides.write_pptx(self.folder / "x.pptx", [])

    @unittest.skipUnless(shutil.which("gridcraft-cli") and shutil.which("wordcraft-cli") and shutil.which("deckcraft-cli"),
                         "the Craft apps are not installed")
    def test_a_real_office_app_reads_what_happy_bot_writes(self):
        office_files.write_xlsx(self.folder / "t.xlsx", "Temps", ROWS, {"type": "column", "title": "T"})
        info = subprocess.run(["gridcraft-cli", "info", str(self.folder / "t.xlsx")], capture_output=True, text=True, check=True)
        self.assertIn('ColumnClustered "T"', info.stdout)
        self.assertNotIn("Warning", info.stderr + info.stdout)
        office_files.write_docx(self.folder / "d.docx", "# Hi\n\n- a")
        words = subprocess.run(["wordcraft-cli", "text", str(self.folder / "d.docx")], capture_output=True, text=True, check=True)
        self.assertIn("Hi", words.stdout)
        office_slides.write_pptx(self.folder / "s.pptx", [{"title": "One"}, {"title": "Two", "points": ["x"]}])
        slides = subprocess.run(["deckcraft-cli", "info", str(self.folder / "s.pptx")], capture_output=True, text=True, check=True)
        self.assertIn('"title": "Two"', slides.stdout)


class PictureSlideTest(FolderCase):
    def test_picture_sizes_and_places(self):
        self.assertEqual([office_slides.picture_size(data) for data in (PNG, JPEG, GIF, b"text")],
                         [(1600, 900), (600, 900), (40, 20), (0, 0)])
        self.assertEqual(office_slides.picture_box((1600, 900), True), (500, 192, 406, 228))  # wide, beside points
        self.assertEqual(office_slides.picture_box((600, 900), False), (360, 126, 240, 360))  # tall, under the title

    def test_a_picture_is_embedded_in_happy_bots_own_presentation(self):
        (self.folder / "p.png").write_bytes(PNG)
        office_slides.write_pptx(self.folder / "s.pptx", [{"title": "Trip", "points": ["a"], "picture": str(self.folder / "p.png")},
                                                          {"title": "Plain"}])
        with zipfile.ZipFile(self.folder / "s.pptx") as archive:
            self.assertEqual(archive.read("ppt/media/image1.png"), PNG)
            self.assertIn(b'Extension="png"', archive.read("[Content_Types].xml"))
            self.assertIn(b"../media/image1.png", archive.read("ppt/slides/_rels/slide1.xml.rels"))
            self.assertNotIn(b"image", archive.read("ppt/slides/_rels/slide2.xml.rels"))
        parts(self.folder / "s.pptx")  # every part is well-formed XML

    def test_the_tool_takes_only_pictures_it_may_read(self):
        (self.folder / "notes.txt").write_text("not a picture")
        for picture, message in (("relative.png", "neither a full path nor a photo"),
                                 (str(self.folder / "notes.txt"), "not a PNG, JPEG or GIF")):
            with self.subTest(picture=picture), self.assertRaisesRegex(ToolFailure, message):
                office_tools.create_presentation({"title": "x", "slides": [{"title": "a", "picture": picture}],
                                                  "folder": str(self.folder), "open": False}, lambda: {})

    def test_a_photo_found_by_search_goes_on_a_slide_by_its_id(self):
        from happy_bot import photo_library
        from happy_bot.tools import photo_search
        (self.folder / "beach.png").write_bytes(PNG)
        seen = []
        original = office_slides.write_pptx

        def write(path, slides):
            seen.extend(Path(slide["picture"]).read_bytes()[:4] for slide in slides)
            seen.append([slide["picture"] for slide in slides])
            original(path, slides)

        hits = {"local": {"id": "local", "title": "beach.png", "location": str(self.folder / "beach.png")},
                "heic": {"id": "heic", "title": "IMG_1.HEIC", "location": "/nowhere/IMG_1.HEIC"}}
        with mock.patch.object(photo_search, "remembered", side_effect=hits.get), \
                mock.patch.object(photo_library, "preview", return_value=JPEG) as preview, \
                mock.patch.object(office_slides, "write_pptx", side_effect=write):
            office_tools.create_presentation({"title": "Trip", "slides": [{"title": "A", "picture": "local"},
                                                                           {"title": "B", "picture": "heic"}],
                                              "folder": str(self.folder), "open": False}, lambda: {"photos": {}})
        preview.assert_called_once()  # only the photo with no usable file here is fetched from Immich
        local, fetched = seen[-1]
        self.assertEqual(local, str(self.folder / "beach.png"))
        self.assertTrue(fetched.endswith("slide-2.jpeg"))
        self.assertEqual(seen[:2], [PNG[:4], JPEG[:4]])
        self.assertFalse(Path(fetched).exists())  # the fetched copy is gone once the file is made

    @unittest.skipUnless(shutil.which("deckcraft-cli"), "DeckCraft is not installed")
    def test_deckcraft_reads_a_picture_slide(self):
        (self.folder / "p.gif").write_bytes(b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04"
                                            b"\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;")
        office_slides.write_pptx(self.folder / "s.pptx", [{"title": "Pic", "points": ["x"], "picture": str(self.folder / "p.gif")}])
        slides = subprocess.run(["deckcraft-cli", "info", str(self.folder / "s.pptx")], capture_output=True, text=True, check=True)
        self.assertIn('"shapes": 3', slides.stdout)


class CraftTest(FolderCase):
    def test_the_craft_apps_get_the_right_commands(self):
        sent = []

        def run(command, **_options):
            sent.append(command)
            if command[1] == "run" and command[0].endswith("gridcraft-cli"):
                source = command[command.index("--cmd") + 1].split("=", 1)[1]
                self.assertIn('"sheet": "Temps"', source)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(office_craft, "cli", side_effect=lambda app: (f"/usr/bin/{app}-cli",)), \
                mock.patch.object(office_craft.subprocess, "run", run):
            office_craft.spreadsheet(self.folder / "t.xlsx", "Temps", ROWS, {"type": "line", "title": "T"})
            (self.folder / "p.png").write_bytes(PNG)
            office_craft.presentation(self.folder / "s.pptx", [{"title": "A", "points": ["b"]}, {"title": "C"},
                                                               {"title": "D", "points": ["e"], "picture": str(self.folder / "p.png")}])
            office_craft.document(self.folder / "d.docx", "# Hi")
        sheet, deck, words = sent
        self.assertIn('insert.chart={"range": "\'Temps\'!A1:C4", "type": "line", "title": "T", "at": "E2"}', sheet)
        self.assertEqual(sheet[-2:], ["--out", str(self.folder / "t.xlsx")])
        self.assertIn('slide.delete={"index": 0}', deck)
        self.assertIn('slide.new={"layout": "titleOnly", "title": "D"}', deck)
        self.assertIn('format.size={"size": 24}', deck)
        self.assertIn(f'insert.picture={{"path": "{self.folder / "p.png"}", "rect": [500, 192, 406, 228]}}', deck)
        self.assertEqual(words[:2], ["/usr/bin/wordcraft-cli", "convert"])

    def test_a_failing_app_is_reported(self):
        failed = SimpleNamespace(returncode=2, stdout="", stderr="bad sheet")
        with mock.patch.object(office_craft, "cli", return_value=("/usr/bin/gridcraft-cli",)), \
                mock.patch.object(office_craft.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(office_craft.CraftError, "bad sheet"):
                office_craft.spreadsheet(self.folder / "t.xlsx", "S", ROWS, None)


class ToolTest(FolderCase):
    def setUp(self):
        super().setUp()
        self.opened = []
        patcher = mock.patch.object(office_tools.subprocess, "Popen", side_effect=lambda command, **_: self.opened.append(command))
        patcher.start()
        self.addCleanup(patcher.stop)

    def settings(self, suite=""):
        return lambda: {"office": {"suite": suite}, "folders": {"Documents": str(self.folder)}}

    def test_a_spreadsheet_is_written_named_after_its_title_and_never_replaces_a_file(self):
        with mock.patch.object(office_tools.shutil, "which", return_value="/usr/bin/xdg-open"):
            first = office_tools.create_spreadsheet({"title": "Temps: 2026", "rows": ROWS, "chart": {"type": "line"}}, self.settings())
            second = office_tools.create_spreadsheet({"title": "Temps: 2026", "rows": ROWS}, self.settings())
        self.assertEqual(first, f"Created {self.folder / 'Temps  2026.xlsx'}. "
                                "Asked the desktop to open it with the default app.")
        self.assertIn(f"Created {self.folder / 'Temps  2026 2.xlsx'}.", second)
        self.assertEqual(self.opened[0], ["xdg-open", str(self.folder / "Temps  2026.xlsx")])
        self.assertEqual(undo_journal.pending()[0]["kind"], "file_created")
        with self.assertRaisesRegex(ToolFailure, "chart is"):
            office_tools.create_spreadsheet({"title": "x", "rows": ROWS, "chart": {"type": "radar"}}, self.settings())

    def test_registered_office_tools_choose_project_documents_or_explicit_folder(self):
        project = self.folder / "project"
        project.mkdir()
        destination = self.folder / "elsewhere"
        registry = ToolRegistry([project_workspace.selection_tool(), *office_tools.office_tools(self.settings())])
        chat = Conversation("office-project")
        token = project_workspace.current_chat.set(chat)
        self.addCleanup(project_workspace.current_chat.reset, token)
        writers = (("create_document", ".docx", {"text": "# Expedition"}),
                   ("create_spreadsheet", ".xlsx", {"rows": ROWS}),
                   ("create_presentation", ".pptx", {"slides": [{"title": "Expedition"}]}))

        def verify_files(expected, **output):
            for tool, suffix, content in writers:
                args = {"title": "Expedition", "open": False, **content, **output}
                ok, result = registry.run(tool, args)
                self.assertTrue(ok, result)
                path = expected / ("Expedition" + suffix)
                self.assertIn(f"Created {path}.", result)
                self.assertTrue(zipfile.is_zipfile(path))

        verify_files(self.folder)  # configured Documents in a chat without a project
        ok, result = registry.run("select_workspace", {"folder": str(project)})
        self.assertTrue(ok, result)
        verify_files(project)
        verify_files(project / "reports", folder="reports")
        verify_files(destination, folder=str(destination))
        # A project-relative alias cannot expose a private folder to the file writer.
        (project / "hidden").symlink_to(destination, target_is_directory=True)
        with mock.patch("happy_bot.tool_storage.private_paths", return_value={destination}):
            ok, result = registry.run("create_document", {"title": "Secret", "text": "x", "open": False, "folder": "hidden"})
            self.assertFalse(ok)
            self.assertIn("private", result)
            self.assertFalse((destination / "Secret.docx").exists())

    def test_the_craft_suite_makes_the_file_and_a_failure_falls_back(self):
        with mock.patch.object(office_craft, "available", return_value=True), \
                mock.patch.object(office_craft, "presentation") as craft, \
                mock.patch.object(office_apps, "open_command", return_value=["/usr/bin/deckcraft", "x"]):
            result = office_tools.create_presentation({"title": "Deck", "slides": [{"title": "A"}]}, self.settings("craft"))
        craft.assert_called_once()
        self.assertIn("Asked DeckCraft to open it.", result)
        with mock.patch.object(office_craft, "available", return_value=True), \
                mock.patch.object(office_craft, "document", side_effect=office_craft.CraftError("boom")), \
                mock.patch.object(office_apps, "open_command", return_value=["/usr/bin/wordcraft", "x"]):
            result = office_tools.create_document({"title": "Letter", "text": "# Hi"}, self.settings("craft"))
        self.assertIn("WordCraft failed: boom; Happy Bot wrote the file itself.", result)
        self.assertIn("word/document.xml", parts(self.folder / "Letter.docx"))

    def test_opening_needs_an_office_file(self):
        (self.folder / "notes.txt").write_text("x")
        with self.assertRaisesRegex(ToolFailure, "not an office file"):
            office_tools.open_office_file({"path": str(self.folder / "notes.txt")}, self.settings())

    def test_unavailable_suite_falls_back_to_desktop_and_reports_launch_failures(self):
        path = self.folder / "Notes.xlsx"
        with mock.patch.object(office_apps, "open_command", return_value=[]):
            with mock.patch.object(office_tools.shutil, "which", return_value=None):
                receipt = office_tools.create_spreadsheet({"title": "Notes", "rows": ROWS}, self.settings("libreoffice"))
                self.assertTrue(zipfile.is_zipfile(path))
                self.assertIn(f"Created {path}. Could not request opening the file.", receipt)
                self.assertEqual(self.opened, [])
            with mock.patch.object(office_tools.shutil, "which", return_value="/usr/bin/xdg-open"):
                receipt = office_tools.open_office_file({"path": str(path)}, self.settings("libreoffice"))
                self.assertIn("Asked the desktop to open it with the default app.", receipt)
                self.assertEqual(self.opened, [["xdg-open", str(path)]])
                with mock.patch.object(office_tools.subprocess, "Popen", side_effect=OSError("launch failed")):
                    receipt = office_tools.open_office_file({"path": str(path)}, self.settings("libreoffice"))
                    self.assertIn("Could not start the file opener: launch failed.", receipt)


class RouteTest(unittest.TestCase):
    def test_the_install_job_runs_the_suites_command_outside_the_sandbox(self):
        ran = []
        job = office_routes.InstallJob()
        server = SimpleNamespace(settings={"agent": {"terminal": "konsole"}})
        job.start(server, "libreoffice", run=lambda arguments, terminal, sandbox: ran.append((arguments, terminal, sandbox)) or "ok")
        for _ in range(100):
            if job.status()["state"] != "working":
                break
            import time
            time.sleep(0.02)
        self.assertEqual(job.status(), {"state": "done", "suite": "libreoffice", "error": ""})
        self.assertEqual(ran, [({"command": "flatpak install --user -y flathub org.libreoffice.LibreOffice"}, "konsole", False)])
        with self.assertRaisesRegex(ValueError, "download page"):
            job.start(server, "nextcloud")

    def test_only_an_installed_suite_can_be_chosen(self):
        saved = []
        server = SimpleNamespace(settings={"office": {"suite": ""}}, office_install=office_routes.InstallJob(),
                                 mutate_settings=lambda change: saved.append(change))
        with mock.patch.object(office_apps, "installed", return_value=[{"id": "craft", "installed": False, "complete": False}]):
            status, reply = office_routes.save(server, {}, {"suite": "craft"})
        self.assertEqual((status, reply["error"]), (400, "That office suite is not installed yet."))
        self.assertEqual(saved, [])


if __name__ == "__main__":
    unittest.main()
