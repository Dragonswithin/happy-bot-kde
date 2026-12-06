"""Exercise real private-directory and SQLite sidecar moves in an isolated data home.

Each test gets its own data and settings folders. Moves run for real between folders of the temporary
directory; the failure tests check that the original store stays in use, that the reason is recorded for
the storage screen, and that applying saved moves (the daemon unit's start hook) never raises.
"""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from happy_bot import daemon_http
from happy_bot import feature_locations as locations
from happy_bot import photo_index


class FeatureLocationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root/"data"), "XDG_CONFIG_HOME": str(self.root/"config")})
        env.start()
        self.addCleanup(env.stop)

    def test_move_switch_and_restore_history(self):
        alias, = locations.anchors("history")
        alias.mkdir(parents=True)
        (alias/"item").write_bytes(b"existing")
        (alias/"link").symlink_to("item")
        for name in ("ssd", "disk", ""):
            folder = str(self.root/name) if name else ""
            locations.schedule("history", folder)
            self.assertEqual((alias/"item").read_bytes(), b"existing")
            locations.apply_pending()
            self.assertEqual(locations.state()["history"], {"folder": folder})
            self.assertEqual((alias/"item").read_bytes(), b"existing")
            self.assertTrue((alias/"link").is_symlink())
            self.assertEqual(alias.is_symlink(), bool(name))
            self.assertEqual(alias.resolve(), locations.target_for(folder, "history", alias))
        self.assertFalse(any((self.root/"ssd").rglob("item")))

    def test_new_install_writes_first_voice_to_selected_drive(self):
        from happy_bot.read_aloud import voice_folder
        folder = self.root/"ssd"
        locations.schedule("voices", str(folder))
        self.assertNotIn("pending", locations.state()["voices"])
        (voice_folder()/"first-voice").write_bytes(b"voice")
        self.assertEqual((locations.target_for(folder, "voices", voice_folder())/"first-voice").read_bytes(), b"voice")

    def test_unmounted_volume_keeps_source_and_reports_error(self):
        alias, = locations.anchors("history")
        alias.mkdir(parents=True)
        (alias/"item").write_bytes(b"original")
        locations.schedule("history", str(self.root/"ssd"))
        records = locations.state()
        records["history"]["filesystem"] = -1
        locations.save(records)
        locations.apply_pending()
        self.assertIn("unavailable", locations.state()["history"]["error"])
        self.assertFalse(alias.is_symlink())
        self.assertEqual((alias/"item").read_bytes(), b"original")

    def test_a_store_that_cannot_be_read_completely_stays_where_it_is(self):
        alias, = locations.anchors("history")
        alias.mkdir(parents=True)
        (alias/"item").write_bytes(b"original")
        locked = alias/"written-by-a-container"
        locked.write_bytes(b"private")
        locked.chmod(0)  # as a file a container wrote for another user would be
        self.addCleanup(locked.chmod, 0o600)
        folder = self.root/"ssd"
        locations.schedule("history", str(folder))
        locations.apply_pending()
        error = locations.state()["history"]["error"]
        self.assertIn("could not be copied completely", error)
        self.assertIn("another account or to a container", error)
        self.assertFalse(alias.is_symlink())
        self.assertEqual((alias/"item").read_bytes(), b"original")
        kept = locations.target_for(str(folder), "history", alias).parent
        self.assertEqual(list(kept.iterdir()), [])  # neither a partial copy nor its staging folder remains

    def test_an_interrupted_move_leaves_nothing_behind_on_the_next_try(self):
        alias, = locations.anchors("voices")
        alias.mkdir(parents=True)
        (alias/"voice").write_bytes(b"original")
        folder = self.root/"ssd"
        locations.schedule("voices", str(folder))
        parent = locations._destination_parent(str(folder), "voices")  # private, as an earlier attempt made it
        self.assertEqual(parent, locations.target_for(str(folder), "voices", alias).parent)
        stale = parent/(locations.STAGING_PREFIX + "left-by-a-power-cut")
        (stale/"data").mkdir(parents=True)
        (stale/"data"/"half").write_bytes(b"partial")
        locations.apply_pending()
        self.assertEqual(locations.state()["voices"], {"folder": str(folder)})
        self.assertEqual([p.name for p in parent.iterdir()], ["voices"])
        self.assertEqual((alias/"voice").read_bytes(), b"original")

    def test_applying_saved_moves_never_stops_the_daemon_from_starting(self):
        alias, = locations.anchors("history")
        alias.mkdir(parents=True)
        (alias/"item").write_bytes(b"original")
        locations.schedule("history", str(self.root/"ssd"))
        for failure in (RuntimeError("unexpected"), AttributeError("renameat2"), KeyError("Devices")):
            with self.subTest(failure=failure), patch.object(locations, "_move_directory", side_effect=failure):
                locations.apply_pending()  # reported, not raised
                self.assertTrue(locations.state()["history"]["error"])
                self.assertEqual((alias/"item").read_bytes(), b"original")
        # A damaged plan file is treated as no plan at all.
        for damaged in ("{not json", "[]", '{"history": "ssd"}'):
            locations.state_path().write_text(damaged)
            self.assertEqual(locations.state(), {})
            locations.apply_pending()
        # The start hook itself reports and returns success whatever the mover does.
        with patch.object(locations, "apply_pending", side_effect=MemoryError()), \
                contextlib.redirect_stderr(io.StringIO()) as shown:
            self.assertEqual(daemon_http.main(["--apply-storage"]), 0)
        self.assertIn("Could not apply the saved storage plan", shown.getvalue())

    def test_a_volume_is_recognised_by_a_name_that_survives_a_reboot(self):
        with patch.object(locations.storage, "_mount", return_value=("/tank/home", "zfs", "tank/home")):
            self.assertEqual(locations.volume_identity(self.root), "zfs:tank/home")
        identity = locations.volume_identity(self.root)
        self.assertEqual(identity, locations.volume_identity(self.root/"data"))
        self.assertRegex(identity, r"^(?:uuid:.+|[\w.]+:.*)$")
        with patch.object(locations.storage, "_mount", return_value=("/mnt/x", "xfs", "/dev/happy-bot-no-such-device")):
            # A device without a UUID link falls back to its type and source.
            self.assertEqual(locations.volume_identity(self.root), "xfs:/dev/happy-bot-no-such-device")

    def test_occupied_destination_preserves_both_copies(self):
        alias, = locations.anchors("voices")
        alias.mkdir(parents=True)
        (alias/"voice").write_bytes(b"original")
        folder = self.root/"target"
        dest = locations.target_for(folder, "voices", alias)
        dest.mkdir(parents=True, mode=0o700)
        (dest/"different").write_bytes(b"keep")
        locations.schedule("voices", str(folder))
        locations.apply_pending()
        self.assertTrue(locations.state()["voices"]["error"])
        self.assertEqual((alias/"voice").read_bytes(), b"original")
        self.assertTrue((dest/"different").exists())

    def test_sqlite_sidecars_and_new_writes_follow_location(self):
        old = photo_index.database_path()
        old.parent.mkdir(parents=True)
        old.write_bytes(b"db")
        Path(str(old)+"-wal").write_bytes(b"wal")
        folder = self.root/"target"
        locations.schedule("photo_index", str(folder))
        locations.apply_pending()
        relocated = photo_index.database_path()
        self.assertTrue(relocated.resolve().is_relative_to(folder))
        self.assertEqual(Path(str(relocated)+"-wal").read_bytes(), b"wal")
        relocated.write_bytes(b"updated")
        locations.schedule("photo_index", "")
        locations.apply_pending()
        self.assertEqual(photo_index.database_path(), old)
        self.assertEqual(old.read_bytes(), b"updated")
