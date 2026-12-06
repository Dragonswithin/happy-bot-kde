"""Tests for the software, power-user and screen tools.

Programs are replaced by recorders or fed canned output, so nothing is
searched, started or stopped for real; the pacman log is a temporary file.
The checks cover how each tool reads its program's output, the arguments it
refuses, and that stopping a program is classed as needing approval.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot.permissions import ApprovalBroker, PermissionGate  # noqa: E402
from happy_bot.tools import apps, developer, installed_software, screen, shell, software  # noqa: E402
from happy_bot.tools.registry import AssessedArguments, RISK_DANGER, ToolFailure, ToolRegistry  # noqa: E402


def result(stdout: str = "", ok: bool = True) -> dict:
    return {"ok": ok, "stdout": stdout, "stderr": "", "returncode": 0 if ok else 1}


class FirmwareUpdateTests(unittest.TestCase):
    def query(self, reply):
        with mock.patch.object(software.shutil, "which", return_value="fwupdmgr"), \
                mock.patch.object(software, "run_command", return_value=reply):
            return software.firmware_updates({})

    def test_versions_and_power_requirement_belong_to_the_named_device(self):
        devices = [{"Name": "Display 8", "Version": "1", "Releases": [{"Version": "2"}],
                    "Flags": ["require-ac"]},
                   {"Name": "Adapter", "Releases": [{"Version": "3"}, {"Version": "2"}]}]
        display, adapter = self.query(result(json.dumps({"Devices": devices}))).split("\n\n")
        self.assertEqual(display.splitlines(), ["Device name: Display 8", "Installed version: 1",
                                               "Available firmware: 2", "Requires external AC power."])
        self.assertEqual(adapter.splitlines(), ["Device name: Adapter", "Installed version: unknown",
                                               "Available firmware: 3, 2"])

    def test_distinguishes_no_updates_from_failed_check(self):
        self.assertIn("No firmware updates", self.query(result('{"Devices": []}')))
        self.assertIn("Could not", self.query(result("{}")))
        self.assertIn("Could not", self.query(result(ok=False)))


class UpdateCheckTests(unittest.TestCase):
    def check(self, replies: dict[str, dict], reboot: str = "", programs=("checkupdates", "yay", "flatpak"), **args) -> str:
        def fake_run(command, timeout=5.0):
            return replies[command[0]]
        with mock.patch.object(software.shutil, "which", side_effect=lambda name: name if name in programs else None), \
                mock.patch.object(software, "run_command", side_effect=fake_run), \
                mock.patch("happy_bot.tools.shell.pending_reboot", return_value=reboot):
            return software.check_updates(args)

    @staticmethod
    def reply(code: int, stdout: str = "") -> dict:
        return {"ok": code == 0, "returncode": code, "stdout": stdout, "stderr": ""}

    def test_waiting_updates_are_listed_with_one_command_and_a_kernel_restart_note(self) -> None:
        text = self.check({"checkupdates": self.reply(0, "linux 6.1-1 -> 6.2-1\nfirefox 1 -> 2\n"),
                           "yay": self.reply(1), "flatpak": self.reply(0, "org.kde.kate\t24.1\n")}, include_update_command=True)
        self.assertTrue(text.startswith("3 updates waiting: 2 from distribution, 1 from Flatpak"))
        self.assertIn("a restart will be needed afterwards", text)
        self.assertIn("yay -Syu && flatpak update -y", text)

    def test_a_source_that_could_not_be_checked_is_not_counted_as_up_to_date(self) -> None:
        text = self.check({"checkupdates": self.reply(1), "yay": self.reply(1), "flatpak": self.reply(0)},
                          reboot="the running kernel (6.1) was replaced by an update")
        self.assertIn("0 updates waiting.", text)
        self.assertIn("Could not check: distribution", text)
        self.assertIn("A restart is already needed", text)
        self.assertNotIn("To update everything", text)

    def test_flatpak_inventory_queries_only_flatpak_and_returns_no_install_command(self):
        result = self.check({"flatpak": self.reply(0, "org.kde.krita 5.4")}, source="Flatpak")
        self.assertIn("org.kde.krita 5.4", result)
        self.assertNotIn("flatpak update -y", result)
        self.assertIn("Could not check: Flatpak", self.check({}, programs=(), source="Flatpak"))

    def test_without_the_programs_it_points_to_discover(self) -> None:
        self.assertIn("plasma-discover --mode update", self.check({}, programs=()))

    def test_the_aur_is_a_source_only_on_arch_based_systems(self) -> None:
        # With only Flatpak, the distribution's updates cannot be read here, and the AUR does not exist.
        elsewhere = self.check({"flatpak": self.reply(0, "org.kde.kate\t24.1\n")}, programs=("flatpak",))
        self.assertIn("Could not check: distribution (", elsewhere)
        self.assertNotIn("AUR", elsewhere)
        # On an Arch-based system without yay, the AUR really was not checked.
        arch = self.check({"checkupdates": self.reply(2), "flatpak": self.reply(0)}, programs=("checkupdates", "flatpak"))
        self.assertIn("Could not check: AUR", arch)


class SoftwareTests(unittest.TestCase):
    def setUp(self):
        # These tests exercise remote search and install choices; installed databases are tested separately below.
        self.enterContext(mock.patch.object(installed_software, "run_command", return_value=result("")))
        self.enterContext(mock.patch.object(installed_software, "installed_applications", return_value=[]))

    def test_search_labels_every_source(self) -> None:
        outputs = {
            "pacman": "extra/firefox 140.0-1\n    Fast browser\n",
            "yay": "aur/firefox-bin 141.0-1 (+10 1.2)\n    Binary build\n",
            "flatpak": "Firefox\torg.mozilla.firefox\tflathub\n",
        }
        with mock.patch.object(software.shutil, "which", return_value="/usr/bin/x"), \
                mock.patch.object(software, "run_command", side_effect=lambda command, timeout=60: result(
                    "" if command[:2] == ["flatpak", "list"] else outputs[command[0]])):
            text = software.search_software({"query": "firefox"})
        self.assertNotRegex(text, r"run_in_terminal|shelly install|Install command")
        self.assertNotIn("[installed]", text)
        self.assertIn("No matching installed package", text)
        self.assertIn("firefox 140.0-1 [extra] - Fast browser", text)
        self.assertIn("firefox-bin 141.0-1 - Binary build", text)
        self.assertIn("Firefox [org.mozilla.firefox] from flathub", text)
        with self.assertRaisesRegex(ToolFailure, "'query'"):
            software.search_software({"query": "x; rm -rf ~"})

    def test_search_marks_what_is_already_installed(self) -> None:
        def run(command, timeout=60):
            return result({
                "pacman": "cachyos-extra-znver4/prismlauncher 11.1.1-1.1 [installed]\n    Minecraft launcher\n"
                          "extra/modrinth-app 0.23.5-1\n    Another launcher\n",
                "yay": "aur/shard 0.1.28-1 (+3 0.10) (Installed)\n    A launcher (CLI)\n",
                "flatpak": ("org.prismlauncher.PrismLauncher\n" if command[1] == "list"
                            else "Prism Launcher\torg.prismlauncher.PrismLauncher\tflathub\n"),
            }[command[0]])
        with mock.patch.object(software.shutil, "which", return_value="/usr/bin/x"), \
                mock.patch.object(software, "run_command", side_effect=run):
            text = software.search_software({"query": "minecraft"})
        self.assertTrue(text.startswith("Already installed: "
                                        "prismlauncher, shard, org.prismlauncher.PrismLauncher\n"), text)
        self.assertIn("prismlauncher 11.1.1-1.1 [cachyos-extra-znver4] [installed] - Minecraft launcher", text)
        self.assertIn("modrinth-app 0.23.5-1 [extra] - Another launcher", text)
        self.assertIn("shard 0.1.28-1 [installed] - A launcher (CLI)", text)
        self.assertIn("Prism Launcher [org.prismlauncher.PrismLauncher] from flathub [installed]", text)
        self.assertNotIn(software.SHELLY_INSTALLS, text)  # "which" finds every program here, Shelly too

    def test_empty_aur_and_flatpak_catalogues_are_distinct_from_failed_queries(self):
        empty = result("")
        warning = {**empty, "stderr": "remote catalogue did not respond"}
        labels = ("AUR (community; prefer names ending in -bin for pre-built)", "Flatpak (all configured remotes)")
        for aur, flatpak, failed in (
                (empty, result("Keine Treffer gefunden\n"), False),
                (warning, {**warning, "stdout": "Keine Treffer gefunden\n"}, True),
                (result("", False), result("", False), True),
                (result("bad catalogue output"), result("bad catalogue output"), True)):
            with self.subTest(aur=aur, flatpak=flatpak), \
                    mock.patch.object(software.gettext, "dgettext", return_value="Keine Treffer gefunden"), \
                    mock.patch.object(software.shutil, "which", side_effect=lambda p: p if p in ("flatpak", "yay") else None), \
                    mock.patch.object(software, "run_command", side_effect=[aur, flatpak]) as run:
                report = software.search_software({"query": "ember-studio"})
                self.assertEqual([item.args[0][:2] for item in run.call_args_list], [["yay", "-Ss"], ["flatpak", "search"]])
                for label in labels:
                    self.assertEqual(label + ":\n  none" in report, not failed)
                if failed:
                    self.assertRegex(report.user_text, r"(?:Could not check|Could not verify all) AUR")
                    self.assertRegex(report.user_text, r"(?:Could not check|Could not verify all) Flatpak")

    def test_without_shelly_no_shelly_commands_are_suggested(self) -> None:
        with mock.patch.object(software.shutil, "which", side_effect=lambda name: None if name == "shelly" else "/usr/bin/x"), \
                mock.patch.object(software, "run_command", side_effect=lambda command, timeout=60: result("")):
            self.assertNotIn("shelly", software.search_software({"query": "minecraft"}).lower())

    def test_repository_install_commands_use_verified_names_and_respect_the_package_manager(self):
        matches = ("extra/orbit 1.2\n  Calendar app\n"
                   "extra/installed 1.0 [installed]\n  Already here\n"
                   "main/same 1.0\n  Preferred build\ncommunity/same 1.5\n  Other build\n"
                   "extra/--option 1.0\n  Invalid package name\n")
        for programs, uid, expected in (({"pacman", "sudo"}, 1000, "sudo pacman -S orbit"),
                                        ({"pacman", "shelly", "sudo"}, 1000, "shelly install standard orbit"),
                                        ({"pacman"}, 0, "pacman -S orbit"), ({"pacman"}, 1000, "")):
            with self.subTest(programs=programs, uid=uid), mock.patch.object(software.os, "geteuid", return_value=uid), \
                    mock.patch.object(software.shutil, "which", side_effect=lambda name: name if name in programs else None), \
                    mock.patch.object(software, "run_command", return_value=result(matches)) as commands:
                answer = software.search_software({"query": "orbit", "operation": "install"})
                commands.assert_called_once_with(["pacman", "-Ss", "orbit"], timeout=60)
                hints = [line.split(": ", 1)[1] for line in answer.splitlines() if "Install command for " in line]
                if expected:
                    self.assertIn(expected, hints)
                    self.assertTrue(all("installed" not in line and "--option" not in line for line in hints))
                else:
                    self.assertEqual(hints, [])
                if expected == "sudo pacman -S orbit":
                    self.assertIn("sudo pacman -S community/same", hints)
                if "shelly" in programs:
                    self.assertFalse(any("pacman" in line for line in hints))

    def test_update_history_and_kernel_reboot_note(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as log:
            log.write("[2026-11-20T10:00:00-0800] [ALPM] upgraded vim (9.0-1 -> 9.1-1)\n"
                      "[2026-11-23T09:00:00-0800] [ALPM] upgraded linux (6.1-1 -> 6.2-1)\n"
                      "[2026-11-23T09:00:01-0800] [ALPM] installed zip (3.0-1)\n")
        self.addCleanup(os.unlink, log.name)
        with mock.patch.object(software, "PACMAN_LOG", Path(log.name)):
            text = software.recent_updates({})
            self.assertIn("1 upgraded, 1 installed", text)
            self.assertNotIn("vim", text)
            self.assertIn("reboot is needed", text)
            self.assertIn("vim", software.recent_updates({"package": "vim"}))

    def test_flatpak_permission_options_are_limited(self) -> None:
        recorder = []
        with mock.patch.object(software, "run_checked", side_effect=lambda command, timeout=20: recorder.append(command) or ""):
            software.set_flatpak_permission({"app": "org.mozilla.firefox", "permission": "--filesystem=~/Music"})
        self.assertEqual(recorder[0], ["flatpak", "override", "--user", "--filesystem=~/Music", "org.mozilla.firefox"])
        with self.assertRaisesRegex(ToolFailure, "'permission'"):
            software.set_flatpak_permission({"app": "org.mozilla.firefox", "permission": "--filesystem=/ --talk-name=x"})


class InstalledPackageTests(unittest.TestCase):
    def lookup(self, query, responses, programs, applications=(), *, local=True, operation="inspect"):
        calls = []
        def run(command, timeout):
            calls.append(command)
            response = responses[tuple(command[:2])]
            return response if isinstance(response, dict) else result(response)
        with mock.patch.object(installed_software.shutil, "which", side_effect=lambda n: n if n in programs else None), \
                mock.patch.object(installed_software.os, "geteuid", return_value=1000), \
                mock.patch.object(installed_software, "installed_applications", return_value=applications), \
                mock.patch.object(installed_software, "run_command", side_effect=run), \
                mock.patch.object(software, "run_command", side_effect=run):
            text = software.search_software({"query": query, "installed_only": local, "operation": operation})
        return text, calls

    @staticmethod
    def launcher():
        return {"id": "com.example.Viewer.desktop", "name": "Blue Viewer", "path": "/usr/share/applications/com.example.Viewer.desktop",
                "generic": "Reader", "keywords": ""}

    def test_launcher_owner_can_be_a_differently_named_native_package_without_a_remote(self):
        records = {("pacman", "-Q"): "blue-toolkit 1.2\nunrelated 2.0\n", ("pacman", "-Qqo"): "blue-toolkit\n"}
        app = self.launcher()
        for programs, command in (({"pacman", "sudo"}, "sudo pacman -R blue-toolkit"),
                                  ({"pacman", "sudo", "shelly"}, "shelly remove standard blue-toolkit")):
            answer, calls = self.lookup(app["id"], records, programs, [app], local=False, operation="remove")
            self.assertIn("blue-toolkit 1.2 [pacman]", answer)
            self.assertIn("Remove via run_in_terminal: " + command, answer)
            self.assertEqual(calls, [["pacman", "-Q"], ["pacman", "-Qqo", "--", app["path"]]])
        with mock.patch.object(apps, "installed_applications", return_value=[app]):
            for arguments in ({}, {"query": "Blue Viewer"}):
                with self.subTest(arguments=arguments):
                    launcher_list = apps.list_applications(arguments)
                    self.assertIn("com.example.Viewer.desktop", launcher_list)
                    self.assertIn("search_software", launcher_list)
                    self.assertIn("installed_only=true", launcher_list)
                    self.assertNotIn("flatpak uninstall", launcher_list)

    def test_default_search_finds_installed_package_absent_from_available_results(self):
        answer, _ = self.lookup("orbit", {("pacman", "-Q"): "orbit 1.0\n", ("pacman", "-Ss"): ""},
                                {"pacman", "sudo"}, local=False)
        self.assertIn("orbit 1.0 [pacman]", answer)
        self.assertNotIn("Remove via", answer)

    def test_installed_only_marks_availability_unknown_without_checking_any_repository(self):
        report, calls = self.lookup("ember-studio", {("pacman", "-Q"): "tide-clock 3.0\n"}, {"pacman"})
        self.assertEqual(calls, [["pacman", "-Q"]])
        self.assertIn("No matching installed package found in pacman", report)
        self.assertRegex(report.lower(), r"(?:repo|availab).*(?:not checked|unchecked|unverified|not searched)")
        self.assertIn("search_software", report)
        self.assertNotRegex(report.user_text, r"search_software|installed_only|run_in_terminal")

    def test_repository_unavailability_and_unparseable_results_do_not_become_no_matches(self):
        for programs, repo_result in (
                (set(), None),
                ({"pacman"}, {**result("", False), "stderr": "failed to read database"}),
                ({"pacman"}, {**result("", False), "returncode": 124}),
                ({"pacman"}, result("unexpected catalogue response\n"))):
            with self.subTest(programs=programs, result=repo_result):
                records = {("pacman", "-Q"): ""}
                if repo_result is not None:
                    records["pacman", "-Ss"] = repo_result
                report, calls = self.lookup("ember-studio", records, programs, local=False)
                self.assertNotIn("Distribution repositories:\n  none", report)
                for evidence in (report, report.user_text):
                    self.assertRegex(evidence.lower(), r"could not (?:check|verify)|not checked|unavailable|unverified|couldn't check")
                self.assertTrue(all(c[:2] in (["pacman", "-Q"], ["pacman", "-Ss"]) for c in calls))

    def test_empty_and_related_distribution_results_are_distinguished_from_an_exact_available_package(self):
        no_match = {**result("", False), "returncode": 1, "stderr": ""}
        related = "community/ember-studio-tools 1.2-1\n  Add-ons\ncommunity/ember-studio-legacy 2.0\n  Extensions\n"
        for output in (no_match, related):
            with self.subTest(output=output):
                report, calls = self.lookup("ember-studio", {("pacman", "-Q"): "", ("pacman", "-Ss"): output},
                                            {"pacman"}, local=False)
                self.assertEqual(calls, [["pacman", "-Q"], ["pacman", "-Ss", "ember-studio"]])
                if output == no_match:
                    self.assertIn("Distribution repositories:\n  none", report)
                else:
                    self.assertIn("ember-studio-tools 1.2-1 [community]", report)
                    self.assertIn("ember-studio-legacy 2.0 [community]", report)
                    for evidence in (report, report.user_text):
                        self.assertRegex(evidence.lower(), r"related (?:distribution )?(?:names|matches|packages)|no exact|"
                                                           r"exact package name was not verified")
                    self.assertNotRegex(report, r"(?m)^  ember-studio \d")

    def test_available_version_does_not_replace_an_installed_version_or_hide_a_local_query_failure(self):
        for inventory in ("ember-studio 3.6-1\n", {**result("", False), "stderr": "cannot open local database"}):
            with self.subTest(inventory=inventory):
                report, _ = self.lookup("ember-studio", {("pacman", "-Q"): inventory,
                                        ("pacman", "-Ss"): "community/ember-studio 4.8-2\n  Lighting editor\n"},
                                        {"pacman"}, local=False)
                for evidence in (report, report.user_text):
                    self.assertIn("ember-studio 4.8-2 [community]", evidence)
                    if isinstance(inventory, str):
                        self.assertIn("ember-studio 3.6-1", evidence)
                    else:
                        self.assertIn("Could not check installed packages", evidence)
                        self.assertNotIn("No matching installed package", evidence)

    def test_native_inventory_identifies_the_local_database_and_flatpak_retains_its_observed_origin(self):
        for database, command, raw, version in (
                ("pacman", "-Q", "tide-lamp 2.1-4\n", "2.1-4"),
                ("dpkg-query", "-W", "installed\ttide-lamp:amd64\t1.4-3\n", "1.4-3"),
                ("rpm", "-qa", "tide-lamp.x86_64\t1.8-5\n", "1.8-5")):
            with self.subTest(database=database):
                report, commands = self.lookup("tide-lamp", {(database, command): raw}, {database})
                self.assertEqual([c[:2] for c in commands], [[database, command]])
                self.assertIn(f"{version} [{database}]", report)
                self.assertIn(version, report.user_text)
                self.assertRegex(report.user_text.lower(), rf"local [^\n]*{database}[^\n]*database")
                self.assertNotRegex(report.user_text.lower(), rf"from [^\n]*{database}|{database} repository")
        row = "com.example.Tide\tTide lamp\t3.4\tuser\tcom.example.Tide/x86_64/stable\tstudio-builds\n"
        report, commands = self.lookup("com.example.Tide", {("flatpak", "list"): row}, {"flatpak"})
        self.assertIn("origin studio-builds", report.user_text)
        self.assertEqual([c[:2] for c in commands], [["flatpak", "list"]])

    def test_lookup_stays_read_only_and_a_requested_install_gets_the_real_one_time_approval(self):
        registry = ToolRegistry([*software.software_tools(), *shell.shell_tools()])
        broker = ApprovalBroker()
        events = []

        def decline(event):
            events.append(event)
            if event["type"] == "approval_required":
                self.assertTrue(broker.resolve(event["id"], "deny"))

        gate = PermissionGate("danger", broker, decline, threading.Event(), timeout=1)
        query = {"query": "orbit"}
        self.assertEqual(gate.check("find", "search_software", query, *registry.assess("search_software", query)),
                         (True, ""))
        answer, calls = self.lookup("orbit", {("pacman", "-Q"): "", ("pacman", "-Ss"): "main/orbit 2\n  Editor\n"},
                                    {"pacman", "sudo"}, local=False, operation="install")
        self.assertEqual(calls, [["pacman", "-Q"], ["pacman", "-Ss", "orbit"]])
        self.assertEqual(events, [])
        self.assertEqual(registry.assess("search_software", query)[0], "read")
        self.assertNotRegex(answer.user_text, r"run_in_terminal|sudo |pacman -S|approval card")
        self.assertIn("use that card", answer)
        command = next(line.split(": ", 1)[1] for line in answer.splitlines() if "Install command for" in line)
        args = {"command": command}
        with mock.patch.object(shell, "privilege_blocked", return_value=""):
            self.assertEqual(registry.precheck("run_in_terminal", args), "")
        allowed, reason = gate.check("install", "run_in_terminal", args, *registry.assess("run_in_terminal", args))
        self.assertFalse(allowed)
        self.assertIn("Do not retry", reason)
        request, resolution = events
        self.assertEqual((request["tool"], request["risk"], request["can_remember"]),
                         ("run_in_terminal", "danger", False))
        self.assertIn("sudo pacman -S orbit", request["summary"])
        self.assertEqual(resolution["decision"], "deny")

    def test_flatpak_installations_are_distinct_without_querying_remotes(self):
        entries = ("com.example.Orbit\tOrbit\t2.1\tuser\tcom.example.Orbit/x86_64/stable\tretired-remote\n"
                   "com.example.Orbit\tOrbit\t2.0\tsystem\tapp/com.example.Orbit/x86_64/stable\tflathub\n"
                   "com.example.Orbit\tOrbit\t1.9\tlab\tcom.example.Orbit/x86_64/beta\t\n")
        native = {"flatpak", "pacman", "sudo"}
        records = {("flatpak", "list"): entries, ("pacman", "-Q"): "orbit 4.0"}
        answer, calls = self.lookup("orbit", records, native, operation="remove")
        self.assertIn("several fit", answer)
        for option, branch in (("--user", "stable"), ("--system", "stable"), ("--installation=lab", "beta")):
            self.assertIn(f"flatpak uninstall {option} app/com.example.Orbit/x86_64/{branch}", answer)
        self.assertIn("sudo pacman -R orbit", answer)
        self.assertNotIn("uninstall orbit", answer)
        self.assertEqual({cmd[1] for cmd in calls}, {"-Q", "list"})
        shelly, _ = self.lookup("orbit", records, native | {"shelly"}, operation="remove")
        self.assertIn("shelly remove flatpak com.example.Orbit --user", shelly)
        self.assertIn("shelly remove flatpak com.example.Orbit --system", shelly)
        self.assertIn("Shelly cannot select this exact installation", shelly)
        self.assertNotIn("flatpak uninstall", shelly)

    def test_debian_and_rpm_use_the_local_package_owner_and_supported_native_manager(self):
        app = self.launcher()
        scenarios = [
            ({"dpkg-query", "apt-get", "sudo"},
             {("dpkg-query", "-W"): "installed\tblue-suite:amd64\t2.5\nconfig-files\tblue-old\t1.0\n",
              ("dpkg-query", "-S"): "blue-suite:amd64: " + app["path"]}, "sudo apt-get remove blue-suite:amd64"),
            ({"rpm", "dnf5", "sudo"}, {("rpm", "-qa"): "blue-suite.x86_64\t2.5-1\n",
                                      ("rpm", "-qf"): "blue-suite.x86_64"}, "sudo dnf5 remove blue-suite.x86_64"),
            ({"rpm", "zypper", "sudo"}, {("rpm", "-qa"): "blue-suite.x86_64\t2.5-1\n",
                                         ("rpm", "-qf"): "blue-suite.x86_64"}, "sudo zypper remove blue-suite.x86_64"),
        ]
        for tools, records, correct in scenarios:
            with self.subTest(correct=correct):
                answer, _ = self.lookup(app["name"], records, tools, [app], operation="remove")
                self.assertIn(f"Remove via run_in_terminal: {correct}", answer)
                self.assertNotIn("blue-old", answer)
                self.assertNotIn("pacman", answer)

    def test_incomplete_inventory_and_unowned_launchers_never_generate_a_removal_command(self):
        app = self.launcher()
        answer, _ = self.lookup(app["id"], {("pacman", "-Q"): "unrelated 1.0\n", ("pacman", "-Qqo"): "",
                                           ("flatpak", "list"): result("", False)}, {"pacman", "flatpak", "sudo"}, [app])
        self.assertIn("No matching installed package found in pacman", answer)
        self.assertIn("Could not check installed packages in flatpak", answer)
        self.assertNotIn("Remove via", answer)

    def test_parallel_installed_versions_do_not_offer_one_command_removing_both(self):
        answer, _ = self.lookup("kernel", {("rpm", "-qa"): "kernel.x86_64\t3.1\nkernel.x86_64\t3.2\n"},
                                {"rpm", "dnf", "sudo"}, operation="remove")
        self.assertIn("3.1 [rpm]", answer)
        self.assertIn("3.2 [rpm]", answer)
        self.assertIn("Select an exact version", answer)
        self.assertNotIn("Remove via", answer)

    def test_only_a_related_package_name_requires_disambiguation_even_if_it_is_the_only_hit(self):
        answer, _ = self.lookup("orbit", {("pacman", "-Q"): "liborbit-compat 1.2\n"}, {"pacman", "sudo"}, operation="remove")
        self.assertIn("Only related names matched", answer)
        self.assertIn("Confirm the exact package with the user", answer)


class DeveloperTests(unittest.TestCase):
    def test_the_service_and_journal_tools_send_a_container_to_the_container_tool(self) -> None:
        # "Why does ink-worker keep restarting?" was looked for among the services and in the journal only.
        tools = {tool.name: tool for tool in developer.developer_tools()}
        for name in ("user_services", "read_journal"):
            self.assertIn("use containers", tools[name].description, name)

    def test_journal_command_is_built_from_safe_parts(self) -> None:
        seen = []
        with mock.patch.object(developer, "run_command", side_effect=lambda command, timeout=30: seen.append(command) or result("a log line")):
            developer.read_journal({"unit": "NetworkManager", "priority": "err", "since": "2h ago", "contains": "dhcp"})
        self.assertEqual(seen[0][-9:], ["--since", "2h ago", "-u", "NetworkManager", "-p", "err", "--grep", "dhcp",
                                        "--case-sensitive=false"])
        for bad in ({"since": "$(reboot)"}, {"unit": "a b"}, {"priority": "loud"}):
            with self.subTest(bad=bad), self.assertRaises(ToolFailure):
                developer.read_journal(bad)

    def test_a_service_is_read_from_the_users_journal_when_the_systems_has_nothing(self) -> None:
        # A request names a service, seldom which journal holds it. "journalctl -u" on one of the user's own
        # services says "-- No entries --", which a model then reports as no log.
        def journal(mine, **arguments):
            seen = []

            def run(command, timeout=30):
                seen.append("user" if "--user-unit" in command else "system")
                return result("09:20 loom-sync: stale lease" if seen[-1] == "user" and mine else developer.NO_ENTRIES)

            with mock.patch.object(developer, "run_command", side_effect=run):
                return developer.read_journal({"unit": "loom-sync", **arguments}), seen

        self.assertEqual(journal(True), ("09:20 loom-sync: stale lease", ["system", "user"]))
        self.assertEqual(journal(False), (developer.NO_ENTRIES, ["system", "user"]))
        # The call can say which it means, and then only that journal is read.
        self.assertEqual(journal(True, user_unit=True), ("09:20 loom-sync: stale lease", ["user"]))
        self.assertEqual(journal(True, user_unit=False), (developer.NO_ENTRIES, ["system"]))
        tool = next(tool for tool in developer.developer_tools() if tool.name == "read_journal")
        self.assertIn("user_services", tool.parameters["properties"]["user_unit"]["description"])

    def test_services_are_listed_with_the_timers_that_start_them(self) -> None:
        units = ("paper-index.service loaded active running Index the papers\n"
                 "loom-sync.service loaded failed failed Sync the loom\n")
        due = 1900000000  # seconds since the epoch; systemd reports microseconds
        timers = json.dumps([{"next": due * 1_000_000, "last": 0, "unit": "paper-archive.timer",
                              "activates": "paper-archive.service"},
                             {"next": 0, "unit": "idle.timer", "activates": "idle.service"}, "noise"])
        expected = time.strftime("%Y-%m-%d %H:%M", time.localtime(due))
        with mock.patch.object(developer, "run_checked", return_value=units), \
                mock.patch.object(developer, "run_command", return_value=result(timers)) as asked:
            listed = developer.user_services({})
        self.assertEqual(asked.call_args.args[0][:4], ["systemctl", "--user", "list-timers", "--all"])
        self.assertIn("Running: paper-index.service", listed)
        self.assertIn("loom-sync.service loaded failed", listed)
        self.assertIn(f"paper-archive.timer starts paper-archive.service, next run {expected}", listed)
        self.assertIn("idle.timer starts idle.service, no run scheduled", listed)
        # A systemd that answers with its table instead of JSON, or not at all, leaves the timers out.
        for reply in (result("NEXT LEFT LAST PASSED UNIT ACTIVATES"), {"ok": False, "stdout": "", "stderr": "x", "returncode": 1}):
            with mock.patch.object(developer, "run_checked", return_value=units), \
                    mock.patch.object(developer, "run_command", return_value=reply):
                self.assertNotIn("Timers", developer.user_services({}))

    def test_stopping_a_program_needs_approval_and_spares_the_daemon(self) -> None:
        tool = next(tool for tool in developer.developer_tools() if tool.name == "stop_process")
        self.assertEqual(ToolRegistry([tool]).assess("stop_process", {"process": "firefox"})[0], RISK_DANGER)
        killed = []
        listing = result(f"{os.getpid()} python3\n4242 firefox\n")
        with mock.patch.object(developer, "run_command", return_value=listing), \
                mock.patch.object(developer.os, "kill", side_effect=lambda pid, signal: killed.append(pid)):
            self.assertIn("firefox (4242)", developer.stop_process({"process": "firefox"}))
            with self.assertRaisesRegex(ToolFailure, "no process"):
                developer.stop_process({"process": "python3"})
        self.assertEqual(killed, [4242])

    @unittest.skipUnless(shutil.which("git") and shutil.which("bwrap"), "needs Git and bubblewrap")
    def test_git_summary_on_this_repository(self) -> None:
        text = developer.git_summary({"repository": str(Path(__file__).resolve().parent.parent)})
        self.assertTrue(text.startswith("Branch: "))
        with self.assertRaisesRegex(ToolFailure, "not a Git repository"):
            developer.git_summary({"repository": tempfile.gettempdir()})

    @unittest.skipUnless(shutil.which("git") and shutil.which("bwrap"), "needs Git and bubblewrap")
    def test_git_diff_keeps_working_and_index_changes_separate(self):
        registry = ToolRegistry(developer.developer_tools())
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            root = Path(tmp)
            file = root / "notes[1].txt"  # a literal filename, even with pathspec metacharacters
            file.write_text("first version\n")
            (root / "other.txt").write_text("unrelated\n")
            subprocess.run(["git", "-C", tmp, "add", "."], check=True)
            file.write_text("second version\n")
            args = {"repository": tmp, "file": file.name}
            ok, staged = registry.run("git_diff", {**args, "scope": "staged"})
            self.assertTrue(ok, staged)
            self.assertIn("+first version", staged)
            self.assertNotIn("unrelated", staged)
            ok, working = registry.run("git_diff", args)
            self.assertTrue(ok, working)
            self.assertIn("-first version\n+second version", working)
            self.assertFalse(registry.run("git_diff", {**args, "file": "../outside"})[0])
            file.write_text("first version\n")
            self.assertIn("No unstaged changes", registry.run("git_diff", args)[1])

    def test_network_check_resolves_and_checks_a_port(self) -> None:
        with mock.patch.object(developer, "run_command", return_value=result("3 packets transmitted, 3 received, 0% packet loss")):
            text = developer.network_check({"host": "localhost", "port": 1})
        self.assertIn("DNS: localhost is", text)
        self.assertIn("Port 1: closed", text)
        with self.assertRaisesRegex(ToolFailure, "'host'"):
            developer.network_check({"host": "a;b"})


@unittest.skipUnless(shutil.which("git") and shutil.which("bwrap"), "needs Git and bubblewrap")
class GitSummaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q", "-b", "topic")
        self.settings = self.root / "settings.conf"

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=Tester", "-c",
                               "user.email=test@example.invalid", "-c", "commit.gpgSign=false", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def summary(self):
        return developer.git_summary({"repository": str(self.root)})

    def commit_settings(self):
        self.settings.write_text("color=tan\nmargin=4\n")
        self.git("add", "settings.conf")
        self.git("commit", "-qm", "Initial settings")

    def test_two_edits_to_the_same_file_list_both_scopes_and_lead_to_both_values(self):
        self.commit_settings()
        self.settings.write_text("color=moss\nmargin=4\n")
        self.git("add", "settings.conf")
        self.settings.write_text("color=moss\nmargin=9\n")
        summary = self.summary()
        self.assertEqual(summary.user_text, "Branch: topic\nStaged: 1 · Unstaged: 1")
        self.assertIn("Staged: 1\n  modified settings.conf\nUnstaged: 1\n  modified settings.conf\n", summary)
        self.assertIn("`git diff --cached` for staged changes", summary)
        self.assertIn("`git diff` for unstaged changes", summary)
        self.assertNotIn("git_diff(", summary)
        self.assertIn("+color=moss", self.git("diff", "--cached").splitlines())
        self.assertIn("+margin=9", self.git("diff").splitlines())
        for scope, expected, other in (("staged", "+color=moss", "+margin=9"), ("unstaged", "+margin=9", "+color=moss")):
            patch = developer.git_diff({"repository": str(self.root), "scope": scope, "file": "settings.conf"})
            self.assertIn(expected, patch.splitlines())
            self.assertNotIn(other, patch.splitlines())
            self.assertIn("Lines prefixed with a space are unchanged context.", patch)
            self.assertIn("`git diff` for unstaged" if scope == "staged" else "`git diff --cached` for staged", patch)
            self.assertNotIn("git_diff(", patch)
        combined = developer.git_diff({"repository": str(self.root), "scope": "both", "file": "settings.conf"})
        self.assertEqual(combined.user_text, "Compared settings.conf.\nStaged: changes found · Unstaged: changes found")
        staged, unstaged = combined.split("Unstaged changes (index to working tree):")
        self.assertIn("Staged changes (HEAD to index)", staged)
        self.assertIn("-color=tan\n+color=moss", staged)
        self.assertNotIn(" margin=4", staged)  # an unchanged context line is not an unstaged value
        self.assertIn("-margin=4\n+margin=9", unstaged)
        self.assertNotIn("+color=moss", unstaged)

    def test_long_staged_patch_leaves_room_for_the_unstaged_patch(self):
        self.commit_settings()
        self.settings.write_text("".join(f"setting_{n}=draft\n" for n in range(1000)))
        self.git("add", "settings.conf")
        with self.settings.open("a") as handle:
            handle.write("working_only=added\n")
        registry = ToolRegistry(developer.developer_tools())
        ok, combined = registry.run("git_diff", {"repository": str(self.root), "scope": "both"})
        self.assertTrue(ok, combined)
        self.assertIn("[Diff truncated", combined)
        self.assertIn("Unstaged changes (index to working tree):", combined)
        self.assertIn("+working_only=added", combined.splitlines())

    def test_clean_tree_summary_and_empty_diff_report_the_actual_comparison(self):
        self.commit_settings()
        registry = ToolRegistry(developer.developer_tools())
        ok, summary = registry.run_result("git_summary", {"repository": str(self.root)})
        self.assertTrue(ok, summary)
        self.assertEqual(summary.user_text, "Branch: topic\nWorking tree clean.")
        self.assertIn("Initial settings", summary.model_text)
        ok, patch = registry.run_result("git_diff", {"repository": str(self.root), "scope": "both", "file": "settings.conf"})
        self.assertTrue(ok, patch)
        self.assertEqual(patch.user_text, "Compared settings.conf.\nStaged: no changes · Unstaged: no changes")
        self.assertIn("No staged changes to tracked files.", patch.model_text)


    def test_one_sided_and_untracked_changes_keep_their_columns_and_path_spaces(self):
        self.settings.write_text("color=tan\n")
        self.git("add", "settings.conf")
        self.assertIn("Staged: 1\n  added settings.conf\nUnstaged: none", self.summary())
        self.assertTrue(self.summary().endswith("Commits:\nnone"))
        self.git("commit", "-qm", "Initial settings")
        self.settings.write_text("color=moss\n")
        (self.root / " draft notes").touch()
        summary = self.summary()
        self.assertIn("Staged: none\nUnstaged: 1\n  modified settings.conf\nUntracked: 1\n   draft notes", summary)
        self.assertIn("`git diff` for unstaged changes", summary)
        self.assertNotIn("git diff --cached", summary)

    def test_rename_then_modify_reports_new_path_in_worktree_and_detached_commit(self):
        self.commit_settings()
        self.git("checkout", "-q", "--detach")
        self.git("mv", "settings.conf", "new settings")
        (self.root / "new settings").write_text("color=blue\nmargin=4\n")
        summary = self.summary()
        self.assertIn("Branch: detached HEAD at " + self.git("rev-parse", "HEAD")[:12], summary)
        self.assertIn("Staged: 1\n  renamed settings.conf -> new settings\nUnstaged: 1\n  modified new settings", summary)

    def test_conflict_is_distinct_from_changes_ready_to_commit(self):
        self.commit_settings()
        self.git("checkout", "-qb", "other")
        self.settings.write_text("color=red\n")
        self.git("commit", "-qam", "Other choice")
        self.git("checkout", "-q", "topic")
        self.git("branch", "--set-upstream-to=other")
        self.settings.write_text("color=blue\n")
        self.git("commit", "-qam", "Topic choice")
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("merge", "other")
        summary = self.summary()
        self.assertIn("Upstream: other (ahead 1, behind 1)", summary)
        self.assertIn("Staged: none\nUnstaged: none\nUntracked: none\nConflicts: 1\n  settings.conf", summary)


class ScreenTests(unittest.TestCase):
    def test_clipboard_history_stops_at_the_first_empty_item(self) -> None:
        items = ["newest", "older", ""]
        with mock.patch.object(screen.session_dbus, "call", side_effect=lambda *a: (items[a[5][0]],)):
            self.assertEqual(screen.clipboard_history({"limit": 5}), "1. newest\n2. older")

    def test_picked_colour_is_hex(self) -> None:
        with mock.patch.object(screen.session_dbus, "call", return_value=((0xFF3DAEE9,),)):
            self.assertEqual(screen.pick_color({}), "#3daee9")
        with self.assertRaisesRegex(ToolFailure, "'area'"):
            screen.take_screenshot({"area": "everything"})


if __name__ == "__main__":
    unittest.main()
