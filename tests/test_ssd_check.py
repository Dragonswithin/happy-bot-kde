"""Drive selection uses measured reads independently of chat setup."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from happy_bot import ssd_check


class SsdCheckTests(unittest.TestCase):
    def test_eligible_speed_wins_and_insufficient_space_is_never_tested(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rows = [dict(name=name, directory=folder, current=False, folder=str(folder/name))
                    for name in ("full", "slow", "fast", "unsupported")]
            server = SimpleNamespace(runtime_dir=folder, settings={})
            with (patch.object(ssd_check, "block_devices", return_value=[]),
                  patch.object(ssd_check, "candidates", return_value=rows),
                  patch.object(ssd_check.storage, "_free", side_effect=[100, 10**10, 10**9, 10**10]),
                  patch.object(ssd_check, "read_speed", side_effect=[80,180,OSError()]) as speed):
                result = ssd_check.check(server)
            self.assertEqual(result[0]["name"], "fast")
            self.assertTrue(result[0]["recommended"])
            self.assertEqual(speed.call_count, 3)
            self.assertEqual(sum(bool(row.get("recommended")) for row in result), 1)
            self.assertEqual(result[0]["free"], 10**9)
            self.assertNotIn("required", result[0])
            self.assertTrue(all("directory" not in row for row in result))

    def test_unmounted_ssd_is_listed_and_rotating_disks_are_excluded(self):
        disks = [dict(name="nvme0n1", type="disk", rota=False, model="SSD", mountpoints=[]),
                 dict(name="sda", type="disk", rota=True, model="HDD", mountpoints=[])]
        self.assertEqual(ssd_check.candidates(disks, Path.home()),
                         [{"name":"SSD", "mount":"", "problem":"No writable mounted volume"}])
