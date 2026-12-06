"""download_storage.py: the large-downloads folder setting, which folders may hold it, and moving what is
already downloaded (on one drive and across drives) with everything put back when a step fails.
Nothing outside temporary folders is touched; the local chat unit and the reader restart are faked."""

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import download_storage, local_chat, settings as settings_store  # noqa: E402


class StorageSettingTest(unittest.TestCase):
    def test_the_setting_is_an_absolute_folder_or_the_default(self):
        self.assertEqual(settings_store.default_settings()["storage"], {"large_downloads": ""})
        self.assertEqual(download_storage.validate_storage({"large_downloads": "/data/big/"}), {"large_downloads": "/data/big"})
        for bad in ({"large_downloads": "relative"}, {"large_downloads": 3}, {"other": ""}, []):
            with self.assertRaises(download_storage.StorageError):
                download_storage.validate_storage(bad)
        with self.assertRaises(settings_store.SettingsError):
            settings_store.validate_settings({"storage": {"large_downloads": "relative"}})

    def test_the_folders_follow_the_setting(self):
        chosen = {"storage": {"large_downloads": "/data/big"}}
        self.assertEqual(download_storage.library_folder(chosen), Path("/data/big/library"))
        self.assertEqual(download_storage.local_chat_folder(chosen), Path("/data/big/local-chat"))
        self.assertEqual(download_storage.library_folder({}).parts[-2:], ("happy-bot", "library"))
        self.assertEqual(download_storage.local_chat_folder({}).parts[-3:], ("happy-bot", "features", "local-chat"))


class FolderCheckTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def test_sync_folders_are_refused_and_other_folders_report_free_space(self):
        synced = self.home / "Nextcloud"
        synced.mkdir()
        (self.home / ".config/Nextcloud").mkdir(parents=True)
        (self.home / ".config/Nextcloud/nextcloud.cfg").write_text(f"[Accounts]\n0\\Folders\\1\\localPath={synced}/\n")
        (self.home / ".config/syncthing").mkdir(parents=True)
        (self.home / ".config/syncthing/config.xml").write_text(
            f'<configuration><folder id="a" path="{self.home / "Shared"}"></folder></configuration>')
        self.assertEqual(set(download_storage.sync_folders(self.home)), {synced, self.home / "Shared"})
        refused = download_storage.inspect(str(synced / "big"), self.home)
        self.assertFalse(refused["ok"])
        self.assertIn("sync client", refused["problem"])
        fine = download_storage.inspect(str(self.home / "Big downloads"), self.home)  # made when used
        self.assertTrue(fine["ok"])
        self.assertGreater(fine["free"], 0)
        self.assertFalse(download_storage.inspect("relative/folder", self.home)["ok"])

    def test_network_folders_are_found_from_the_mount_table(self):
        table = self.home / "mountinfo"
        table.write_text("22 1 0:21 / / rw - btrfs /dev/nvme0n1p2 rw\n"
                         "40 22 0:50 / /mnt/nas\\040share rw - nfs4 nas:/export rw\n")
        self.assertEqual(download_storage._mount(Path("/mnt/nas share/films"), str(table))[1], "nfs4")
        self.assertEqual(download_storage._mount(Path("/home/user"), str(table))[1], "btrfs")


class MoveTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        data = self.root / "data"
        patcher = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data)})
        patcher.start()
        self.addCleanup(patcher.stop)
        # Downloaded by the Wikipedia-only version: its folder stays the library's until a move.
        self.old_wikipedia = data / "happy-bot/wikipedia"
        self.old_wikipedia.mkdir(parents=True)
        (self.old_wikipedia / "wikipedia_en_all_nopic_2026-08.zim").write_bytes(b"z" * 5000)
        self.old_chat = data / "happy-bot/features/local-chat"
        (self.old_chat / "models/blobs").mkdir(parents=True)
        (self.old_chat / "models/blobs/sha256-1").write_bytes(b"m" * 7000)
        settings = settings_store.default_settings()
        entry = {"command": "/usr/bin/openzim-mcp", "args": ["--mode", "advanced", str(self.old_wikipedia)]}
        settings["tool_servers"] = {"wikipedia": entry}
        settings["library"].update(server="wikipedia", folders=[str(self.old_wikipedia)], books=["wikipedia_en_all_nopic"])
        self.server = SimpleNamespace(
            settings=settings, manage_units=True, unit_dir=self.root / "units",
            library_download=SimpleNamespace(running=False), local_chat_setup=SimpleNamespace(worker=None),
            mcp=mock.Mock(), download_storage=download_storage.MoveJob())

        def mutate(change):
            import copy
            changed = copy.deepcopy(self.server.settings)
            change(changed)
            self.server.settings = settings_store.validate_settings(changed)
            return self.server.settings

        self.server.mutate_settings = mutate
        for name, value in (("pause", True), ("relocate", None)):
            patcher = mock.patch.object(local_chat, name, return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def move(self, folder, kind="large_downloads"):
        job = self.server.download_storage
        job.start(self.server, str(folder), kind)
        job._thread.join(10)
        return job.status()

    def test_a_move_takes_the_downloads_along_and_points_everything_at_them(self):
        target = self.root / "big"
        self.assertEqual(download_storage.library_folder(self.server.settings), self.old_wikipedia)
        state = self.move(target)
        self.assertEqual(state["state"], "done", state)
        self.assertEqual(state["done_bytes"], state["total_bytes"])
        self.assertEqual((target / "library/wikipedia_en_all_nopic_2026-08.zim").read_bytes(), b"z" * 5000)
        self.assertEqual((target / "local-chat/models/blobs/sha256-1").read_bytes(), b"m" * 7000)
        self.assertFalse((self.old_wikipedia / "wikipedia_en_all_nopic_2026-08.zim").exists())
        self.assertFalse(self.old_chat.exists())
        settings = self.server.settings
        self.assertEqual(settings["storage"]["large_downloads"], str(target))
        self.assertEqual(settings["library"]["folders"], [str(target / "library")])
        self.assertEqual(settings["tool_servers"]["wikipedia"]["args"], ["--mode", "advanced", str(target / "library")])
        self.assertEqual(download_storage.library_folder(settings), target / "library")
        self.server.mcp.restart.assert_called_once_with("wikipedia")
        self.pause.assert_called_once()
        self.assertEqual(self.relocate.call_args_list[-1],
                         mock.call(self.server.unit_dir, target / "local-chat", restart=True))  # the engine runs again

    def test_model_and_library_moves_are_independent_after_shared_setup(self):
        shared = self.root / "shared"
        self.assertEqual(self.move(shared)["state"], "done")
        self.relocate.reset_mock()
        self.server.mcp.restart.reset_mock()
        models = self.root / "models-disk"
        self.server.library_download.running = True
        self.assertEqual(self.move(models, "models")["state"], "done")
        self.server.mcp.restart.assert_not_called()
        self.assertEqual(download_storage.library_folder(self.server.settings), shared / "library")
        self.assertTrue((models/"local-chat/models/blobs/sha256-1").is_file())
        self.server.library_download.running = False
        self.relocate.reset_mock()
        archives = self.root / "archive-disk"
        self.assertEqual(self.move(archives, "archives")["state"], "done")
        self.relocate.assert_not_called()
        self.assertEqual(download_storage.local_chat_folder(self.server.settings), models / "local-chat")
        self.assertEqual(download_storage.picture_folder(self.server.settings), shared / "pictures")
        self.assertTrue(next((archives/"library").glob("*.zim")).is_file())

    def test_a_copy_across_drives_reports_progress_and_deletes_the_original(self):
        real_stat = os.stat
        source_drive = str(self.root / "data")

        def other_drive(path, *args, **kwargs):  # the target folder is on another drive
            info = real_stat(path, *args, **kwargs)
            if not str(path).startswith(source_drive):
                return os.stat_result((*info[:2], info.st_dev + 1, *info[3:]))
            return info

        with mock.patch.object(download_storage.os, "stat", side_effect=other_drive), \
                mock.patch.object(download_storage.os, "rename", wraps=os.rename):
            state = self.move(self.root / "other")
        self.assertEqual(state["state"], "done", state)
        self.assertEqual(state["total_bytes"], 12000)
        self.assertEqual((self.root / "other/local-chat/models/blobs/sha256-1").read_bytes(), b"m" * 7000)
        self.assertFalse(self.old_chat.exists())

    def test_a_failed_step_puts_everything_back(self):
        target = self.root / "big"
        (target / "local-chat").mkdir(parents=True)  # in the way: the second move fails
        state = self.move(target)
        self.assertEqual(state["state"], "failed")
        self.assertIn("already exists", state["message"])
        self.assertTrue((self.old_wikipedia / "wikipedia_en_all_nopic_2026-08.zim").exists())  # moved back
        self.assertFalse((target / "library/wikipedia_en_all_nopic_2026-08.zim").exists())
        self.assertEqual(self.server.settings["storage"]["large_downloads"], "")
        self.assertEqual(self.relocate.call_args, mock.call(self.server.unit_dir, self.old_chat, restart=True))

    def test_no_move_while_a_download_runs(self):
        self.server.library_download.running = True
        with self.assertRaisesRegex(download_storage.StorageError, "library download"):
            self.server.download_storage.start(self.server, str(self.root / "big"))
        self.server.library_download.running = False
        self.server.local_chat_setup.worker = SimpleNamespace(is_alive=lambda: True)
        with self.assertRaisesRegex(download_storage.StorageError, "local chat setup"):
            self.server.download_storage.start(self.server, str(self.root / "big"))


if __name__ == "__main__":
    unittest.main()
