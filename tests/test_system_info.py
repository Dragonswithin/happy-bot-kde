"""Tests for System info (``system_monitor``, ``system_routes``) and the start screen's buttons setting.

Programs are read from a fake ``/proc`` tree built here, so the CPU shares are exact and nothing is
stopped for real (``os.kill`` is recorded). The overview runs against this computer's own ``/proc``
and ``/sys``, checking only its shape, since the numbers change.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import system_monitor, system_routes, ui_settings  # noqa: E402

ME = os.getuid()


def fake_process(proc: Path, pid: int, name: str, ticks: int, pages: int, uid: int = ME, cmdline: str = "") -> None:
    entry = proc / str(pid)
    entry.mkdir(parents=True, exist_ok=True)
    fields = ["S"] + ["0"] * 10 + [str(ticks), "0"] + ["0"] * 10  # utime is the 12th after the state
    (entry / "stat").write_text(f"{pid} ({name}) " + " ".join(fields))
    (entry / "statm").write_text(f"100 {pages} 0 0 0 0 0")
    (entry / "status").write_text(f"Name:\t{name}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    (entry / "cmdline").write_text(cmdline.replace(" ", "\0"))


class ProgramTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proc = Path(tmp.name)
        fake_process(self.proc, 100, "firefox", 1000, 50_000, cmdline="/usr/lib/firefox/firefox -contentproc")
        fake_process(self.proc, 200, "java", 500, 900_000, uid=ME + 1)
        fake_process(self.proc, 300, "plasmashell", 10, 40_000)

    def test_cpu_share_is_measured_between_looks_and_memory_sorts_too(self) -> None:
        programs = system_monitor.Programs(self.proc)
        first = programs.top()
        self.assertTrue(all(item["cpu_percent"] == 0.0 for item in first))  # no earlier look yet
        fake_process(self.proc, 100, "firefox", 1000 + programs._ticks, 50_000,
                     cmdline="/usr/lib/firefox/firefox -contentproc")  # one second of one core
        with mock.patch.object(system_monitor.os, "cpu_count", return_value=4), \
                mock.patch.object(system_monitor.time, "monotonic", side_effect=[programs._previous_time + 1.0]):
            top = programs.top()
        self.assertEqual((top[0]["name"], top[0]["cpu_percent"], top[0]["mine"]), ("firefox", 25.0, True))
        by_memory = programs.top("memory")
        self.assertEqual(by_memory[0]["name"], "java")
        self.assertFalse(by_memory[0]["mine"])
        self.assertTrue(next(item for item in by_memory if item["name"] == "plasmashell")["protected"])

    def test_program_sort_orders_before_applying_the_limit(self) -> None:
        programs = system_monitor.Programs(self.proc)
        with mock.patch.object(programs, "_user", side_effect=lambda uid: "Zoe" if uid == ME else "amy"):
            status, reply = system_routes.programs(mock.Mock(programs=programs), {"sort": ["user"]}, {})
            self.assertEqual(status, 200)
            self.assertEqual([item["pid"] for item in reply["programs"]], [200, 100, 300])
            self.assertEqual(programs.top("user", 1, descending=True)[0]["pid"], 300)
            self.assertEqual(programs.top("memory", 1, descending=False)[0]["pid"], 300)
            self.assertEqual(programs.top("memory", 1)[0]["pid"], 200)

    def test_only_the_users_own_ordinary_programs_are_stopped(self) -> None:
        with mock.patch.object(system_monitor.os, "kill") as kill:
            self.assertEqual(system_monitor.stop(100, self.proc), "Asked firefox to quit.")
            kill.assert_called_once_with(100, signal.SIGTERM)
            for pid, reason in ((200, "another user"), (300, "keeps the desktop"), (999, "no longer running")):
                with self.subTest(pid=pid), self.assertRaisesRegex(system_monitor.StopError, reason):
                    system_monitor.stop(pid, self.proc)
            self.assertEqual(kill.call_count, 1)


class OverviewTests(unittest.TestCase):
    def test_last_restart_uses_previous_system_boot_evidence(self) -> None:
        self.addCleanup(system_monitor._last_restart.cache_clear)
        for message, expected in (
            ("Reached target System Reboot.", "reboot"),
            ("Reached target System Power Off.", "poweroff"),
            ("Kernel panic - not syncing: fatal exception", "kernel_panic"),
            ("Reached target Exit the Session.", "unknown"),
            ("", "unknown"),
        ):
            with self.subTest(message=message), mock.patch.object(system_monitor.subprocess, "run") as run:
                system_monitor._last_restart.cache_clear()
                run.return_value.stdout = message
                self.assertEqual(system_monitor._last_restart(), expected)
                self.assertEqual(system_monitor._last_restart(), expected)
                run.assert_called_once()
                self.assertIn("--boot=-1", run.call_args.args[0])

    def test_hardware_inventory_lists_unmounted_drives_and_skips_virtual_devices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drive = root / "block/nvme0n1"
            (drive / "device").mkdir(parents=True)
            (drive / "device/model").write_text("Test NVMe")
            (drive / "size").write_text("8")
            (root / "block/loop0").mkdir()
            (root / "block/loop0/size").write_text("4")
            inventory = system_monitor._hardware_inventory(root)
            self.assertEqual(inventory["drives"], [
                {"device": "/dev/nvme0n1", "model": "Test NVMe", "total": 4096, "rotational": None},
            ])

    def test_hardware_history_measures_disk_bytes_per_second(self) -> None:
        history = system_monitor.History(size=3)
        with mock.patch.object(system_monitor.time, "monotonic", side_effect=[10, 12, 13]):
            history.hardware([{"id": "gpu", "busy_percent": 20}], {"/dev/sda": 1024})
            sample = history.hardware([{"id": "gpu", "busy_percent": 45}], {"/dev/sda": 3072})
            self.assertEqual(sample["gpu"], {"gpu": [20, 45]})
            self.assertEqual(sample["disk"], [None, 1024])
            self.assertEqual(len(sample["hardware_times"]), len(sample["disk"]))
            self.assertEqual(sample["disk_by_device"]["/dev/sda"], [None, 1024])
            history.clear()
            self.assertEqual(history.hardware([], {"/dev/sda": 4096})["disk"], [None])

    def test_zfs_pool_is_listed_by_name_with_layout_health_and_activity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mounts = root / "mounts"
            mounts.write_text("tank /srv/pool zfs rw,noatime,xattr 0 0\n"
                              "tank/media /srv/pool/media zfs rw 0 0\n"
                              "proc /proc proc rw 0 0\n")
            kstat = root / "kstat"
            (kstat / "tank").mkdir(parents=True)
            (kstat / "tank/state").write_text("DEGRADED\n")
            (kstat / "tank/objset-0x36").write_text(
                "764 1 0x01 26 7072 1 2\nname type data\ndataset_name 7 tank\nnwritten 4 3000\nnread 4 1000\n")
            (kstat / "tank/objset-0x84").write_text("dataset_name 7 tank/media\nnwritten 4 5\nnread 4 6\n")
            usage = mock.Mock(total=1000, free=400)
            with mock.patch.object(system_monitor, "ZFS_KSTAT", kstat), \
                    mock.patch.object(system_monitor.shutil, "disk_usage", return_value=usage), \
                    mock.patch.object(system_monitor, "_zfs_layout", return_value="RAIDZ1 · 4 drives"):
                disks = system_monitor._disks(mounts)
                counters = system_monitor._disk_counters(disks, root / "no-diskstats")
            self.assertEqual(disks[0], {"mount": "/srv/pool", "device": "tank", "filesystem": "zfs", "total": 1000,
                                        "used": 600, "label": "tank", "model": "ZFS RAIDZ1 · 4 drives · DEGRADED",
                                        "raid": ""})
            self.assertEqual([disk["device"] for disk in disks], ["tank", "tank/media"])
            self.assertEqual(counters, {"tank": 4000, "tank/media": 11})

    def test_zfs_layout_counts_data_drives_and_skips_cache_and_spares(self) -> None:
        listing = "tank\n\traidz1-0\n\tsda\n\tsdb\n\tsdc\ncache\n\tnvme0n1\nspares\n\tsdd\n"
        system_monitor._zfs_layout.cache_clear()
        self.addCleanup(system_monitor._zfs_layout.cache_clear)
        with mock.patch.object(system_monitor.shutil, "which", return_value="/usr/bin/zpool"), \
                mock.patch.object(system_monitor.subprocess, "run", return_value=mock.Mock(stdout=listing)):
            self.assertEqual(system_monitor._zfs_layout("tank"), "RAIDZ1 · 3 drives")
        system_monitor._zfs_layout.cache_clear()
        with mock.patch.object(system_monitor.shutil, "which", return_value=None):
            self.assertEqual(system_monitor._zfs_layout("tank"), "")

    def test_history_keeps_the_last_samples_and_the_overview_has_every_part(self) -> None:
        history = system_monitor.History(size=3)
        for load in (10, 20, 30, 40):
            history.add({"cpu_percent": load, "available_memory_percent": 75, "receive_bytes_per_second": 5})
        self.assertEqual([sample["cpu_percent"] for sample in history.samples()], [20, 30, 40])
        overview = system_monitor.overview(history)
        self.assertEqual(set(overview), {"cpu", "memory", "os", "hardware", "gpus", "disks", "network", "battery", "uptime_seconds", "last_restart", "history"})
        self.assertEqual((overview["cpu"]["percent"], overview["history"]["memory"]), (40, [25, 25, 25]))
        self.assertEqual(overview["history"]["times"], [s["time"] for s in history.samples()])
        history.clear()
        self.assertEqual(history.samples(), [])
        history.add({"cpu_percent": 11})
        self.assertEqual([sample["cpu_percent"] for sample in history.samples()], [11])
        self.assertGreater(overview["memory"]["total"], 0)
        self.assertTrue(overview["os"]["name"])
        self.assertTrue(overview["os"]["kernel"])


class RouteTests(unittest.TestCase):
    def test_stop_route_checks_the_pid_reports_refusals_and_logs_stops(self) -> None:
        with tempfile.TemporaryDirectory() as runtime:
            class Server:
                runtime_dir = Path(runtime)

            self.assertEqual(system_routes.stop(Server(), {}, {"pid": "12"})[0], 400)
            self.assertEqual(system_routes.stop(Server(), {}, {"pid": 1})[0], 400)
            with mock.patch.object(system_monitor, "stop", side_effect=system_monitor.StopError("another user")):
                self.assertEqual(system_routes.stop(Server(), {}, {"pid": 4321})[0], 409)
            with mock.patch.object(system_monitor, "stop", return_value="Asked kate to quit."):
                self.assertEqual(system_routes.stop(Server(), {}, {"pid": 4321})[1]["message"], "Asked kate to quit.")
            logged = json.loads((Path(runtime) / "actions.jsonl").read_text().splitlines()[0])
            self.assertEqual((logged["tool"], json.loads(logged["arguments"])), ("stop_program", {"pid": 4321}))


class StartScreenSettingTests(unittest.TestCase):
    def test_buttons_default_to_the_three_and_system_info_is_opt_in(self) -> None:
        self.assertEqual(ui_settings.validate_ui({})["start_screen"], ["files", "web", "calculate", "help", "calendar"])
        self.assertEqual(ui_settings.validate_ui({"start_screen": ["system", "files"]})["start_screen"], ["system", "files"])
        self.assertEqual(ui_settings.validate_ui({"start_screen": []})["start_screen"], [])
        for bad in (["weather"], ["files", "files"], "files", None):
            with self.subTest(bad=bad), self.assertRaises(ui_settings.UiSettingsError):
                ui_settings.validate_ui({"start_screen": bad})


if __name__ == "__main__":
    unittest.main()
