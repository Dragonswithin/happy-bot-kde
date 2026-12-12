import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from happy_bot import hardware_health as health, smart_access, system_routes
from types import SimpleNamespace


class HardwareHealthTests(unittest.TestCase):
    def test_access_uses_inventory_identity_and_fixed_read_only_command(self):
        drive = dict(id="disk", smart_link="/dev/disk/by-id/wwn-123", can_grant=True, access_granted=False)
        monitor = health.HealthMonitor(lambda: {})
        monitor.latest["drives"] = [drive]
        server = SimpleNamespace(manage_units=True, hardware_health=monitor)
        with patch.object(smart_access, "change") as change:
            status, _ = system_routes.smart_permission(server, {}, {"drive":"/dev/sda","enable":True})
            self.assertEqual(status, 400)
            change.assert_not_called()
            status, _ = system_routes.smart_permission(server, {}, {"drive":"disk","enable":True,"path":"/dev/other"})
            self.assertEqual(status, 200)
            change.assert_called_once_with(drive["smart_link"], True)
        second = dict(drive, id="disk2", smart_link="/dev/disk/by-id/wwn-456")
        monitor.latest["drives"].append(second)
        with patch.object(smart_access, "change", side_effect=[None, ValueError("denied")]) as change:
            status, _ = system_routes.smart_permission(server, {}, {"drives":["disk", "unknown"], "enable":True})
            self.assertEqual(status, 400)
            change.assert_not_called()
            status, result = system_routes.smart_permission(server, {}, {"drives":["disk", "disk", "disk2"], "enable":True})
            self.assertEqual((status, result["changed"]), (409, ["disk"]))
            self.assertEqual([c.args for c in change.call_args_list],
                             [(drive["smart_link"], True), (second["smart_link"], True)])
        self.assertEqual(smart_access.command(drive["smart_link"], True)[-8:],
                         ["-n", "standby", "-H", "-A", "-l", "error", "-j", drive["smart_link"]])
        with patch.object(smart_access, "device_links", return_value={}):
            with self.assertRaises(ValueError):
                smart_access.change(drive["smart_link"], True)

    def test_limits_belong_to_the_channel_and_missing_limits_are_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            chip = Path(tmp) / "class/hwmon/hwmon1"
            chip.mkdir(parents=True)
            for field, value in {"name":"nvme", "temp1_input":"83000", "temp1_max":"82000", "temp1_min":"-273150",
                                 "temp2_input":"86000", "temp2_max":"65261850", "fan1_input":"1300"}.items():
                (chip / field).write_text(value)
            rows = {r["label"]:r for r in health.sensors(Path(tmp))}
            self.assertEqual(rows["temp1"]["alarm"], "High temperature")
            self.assertIsNone(rows["temp1"]["low"])
            self.assertIsNone(rows["temp2"]["high"])
            self.assertFalse(rows["temp2"]["alarm"])
            self.assertEqual(rows["fan1"]["unit"], "RPM")

    def test_starting_limits_notes_and_device_precedence(self):
        sensor = health._row("ssd", "nvme", "Composite", 76, "°C")
        sensor["friendly"], sensor["starting_limits"] = health.sensor_profile("nvme", "Composite", "°C")
        from happy_bot.ui_settings import validate_ui
        rules = validate_ui({"sensor_rules":{"ssd":{"mode":"recommended", "note":"Workstation drive"}}})["sensor_rules"]
        result = health.adjusted(sensor, rules)
        self.assertTrue(result["suggested"])
        self.assertEqual((result["high"], result["critical"], result["alarm"]), (75, 85, "High temperature"))
        self.assertIn("Workstation drive", result["display_name"])
        own = health.adjusted(sensor, {"ssd":{"mode":"custom", "high":95}})
        self.assertEqual((own["high"], own["critical"], own["alarm"]), (95, None, ""))
        device = health.adjusted(dict(sensor, high=98), rules)
        self.assertEqual((device["suggested"], device["high"], device["critical"]), (False, 98, None))
        self.assertEqual(health.sensor_profile("unknown", "temp1", "°C"), ("", None))

    def test_cpu_channels_do_not_inherit_generic_limits(self):
        for driver, label in [("k10temp", "Tctl"), ("k10temp", "Tdie"), ("k10temp", "Tccd1"),
                              ("coretemp", "Package id 0"), ("zenpower", "Tctl")]:
            self.assertIsNone(health.sensor_profile(driver, label, "°C")[1])
        self.assertIn("QTH2", health.sensor_profile("cros_ec", "mainboard_ambient@4d", "°C", framework_desktop=True)[0])
        self.assertNotIn("QTH2", health.sensor_profile("cros_ec", "mainboard_ambient@4d", "°C")[0])

    def cpu_fixture(self, name):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        chip = root / "class/hwmon/hwmon0"
        chip.mkdir(parents=True)
        (chip / "name").write_text("k10temp")
        (root / "cpuinfo").write_text(f"model name : {name}\n" * 2)
        for n, label in enumerate(("Tctl", "Tdie", "Tccd1"), 1):
            (chip / f"temp{n}_label").write_text(label)
            (chip / f"temp{n}_input").write_text("95000")
        return chip, lambda: {row["label"]: row for row in health.sensors(root, root)}

    def test_cooling_control_load_stays_visible_and_hardware_and_user_alarms_still_work(self):
        from happy_bot.tools.devices import monitored_temperatures
        chip, read = self.cpu_fixture("AMD Ryzen AI Max+ 395 w/ Radeon 8060S")
        rules = {}
        monitor = health.HealthMonitor(lambda: {"sensor_rules": rules})
        with patch.object(health, "notify", return_value=True) as notify:
            for t in (89, 90, 92, 99, 101, 89, 92):
                (chip / "temp1_input").write_text(str(t * 1000))
                monitor.observe(list(read().values()), [])
            notify.assert_not_called()
            control = next(r for r in monitor.latest["sensors"] if r["label"] == "Tctl")
            self.assertEqual((control["value"], control["high"], control["critical"]), (92, None, None))
            self.assertFalse(control["suggested"])
            self.assertIn("cooling control value", monitored_temperatures(monitor.latest))
            self.assertNotIn("advisory_high", read()["Tccd1"])
            rules[control["id"]] = {"mode": "custom", "high": 90, "note": "My processor"}
            monitor.observe([read()["Tctl"]], [])
            notify.assert_called_once()
            self.assertIn("My processor", notify.call_args.args[1])
            rules[control["id"]] = {"mode": "ignore"}
            monitor.observe([read()["Tctl"]], [])
            self.assertIsNone(monitor.latest["sensors"][0]["value"])
            rules.clear()
            (chip / "temp1_crit").write_text("91000")
            monitor.observe([read()["Tctl"]], [])
            self.assertIn("Critical temperature", notify.call_args.args[1])
            (chip / "temp1_crit_alarm").write_text("1")
            monitor.observe([read()["Tctl"]], [])
            self.assertIn("Hardware alarm", notify.call_args.args[1])
            (chip / "temp1_fault").write_text("1")
            monitor.observe([read()["Tctl"]], [])
            self.assertIn("Sensor fault", notify.call_args.args[1])
            self.assertEqual(notify.call_count, 4)

    def test_amd_advisory_needs_a_matched_die_and_sustained_readings(self):
        from happy_bot.tools.devices import monitored_temperatures
        for name in ("AMD Ryzen AI Max+ 395 w/ Radeon 8060S", "AMD RYZEN AI MAX 385"):
            chip, read = self.cpu_fixture(name)
            die = read()["Tdie"]
            self.assertEqual(die["advisory_high"], 100)
            for channel in ("Tctl", "Tccd1"):
                self.assertNotIn("advisory_high", read()[channel])
            rules = {}
            monitor = health.HealthMonitor(lambda: {"sensor_rules": rules})

            def sample(now, temp):
                with patch.object(health.time, "monotonic", return_value=now):
                    monitor.observe([dict(die, value=temp)], [])

            with patch.object(health, "notify", return_value=True) as notify:
                for t in range(0, 121, 10):
                    sample(t, 100)
                sample(130, 101)
                sample(140, 99)
                for t in range(150, 210, 10):
                    sample(t, 101)
                notify.assert_not_called()
                sample(210, 101)
                sample(220, 102)
                notify.assert_called_once()
                self.assertEqual(notify.call_args.args[::2], ("CPU temperature advisory", "normal"))
                self.assertIn("Tjmax 100 °C", notify.call_args.args[1])
                self.assertIn("one minute above 100°C", monitored_temperatures(monitor.latest))
                rules[die["id"]] = {"mode": "custom", "high": 105}
                for t in range(230, 310, 10):
                    sample(t, 101)
                notify.assert_called_once()
            (chip / "temp2_max").write_text("97000")
            self.assertNotIn("advisory_high", read()["Tdie"])

    def test_amd_advisory_respects_notifications_and_never_delays_device_alarms(self):
        chip, read = self.cpu_fixture("AMD Ryzen AI Max 385 with Radeon 8050S Graphics")
        (chip / "temp2_input").write_text("101000")
        prefs = {"notify_temperature": False}
        monitor = health.HealthMonitor(lambda: prefs)
        with patch.object(health, "notify", return_value=True) as notify:
            for t in range(0, 80, 10):
                with patch.object(health.time, "monotonic", return_value=t):
                    monitor.observe([read()["Tdie"]], [])
            prefs["notify_temperature"] = True
            monitor.observe([read()["Tdie"]], [])
            notify.assert_not_called()
            (chip / "temp2_alarm").write_text("1")
            monitor.observe([read()["Tdie"]], [])
            self.assertIn("Hardware alarm", notify.call_args.args[1])
            self.assertEqual(notify.call_args.args[2], "critical")
            (chip / "temp2_alarm").unlink()
            (chip / "temp2_crit").write_text("100000")
            self.assertNotIn("advisory_high", read()["Tdie"])
            monitor.observe([read()["Tdie"]], [])
            self.assertIn("Critical temperature", notify.call_args.args[1])
            self.assertEqual(notify.call_count, 2)

    def test_unknown_cpu_never_borrows_a_model_limit(self):
        for model in ("", "AMD Ryzen AI Max+ 3950", "AMD Ryzen AI Max 395", "Other", "AMD Ryzen AI Max+ 495"):
            _, read = self.cpu_fixture(model)
            self.assertNotIn("advisory_high", read()["Tdie"])
        chip, read = self.cpu_fixture("AMD Ryzen AI Max 385")
        cpuinfo = chip.parents[2] / "cpuinfo"
        cpuinfo.write_text(cpuinfo.read_text() + "model name : Other\n")
        self.assertNotIn("advisory_high", read()["Tdie"])
        cpuinfo.unlink()
        self.assertNotIn("advisory_high", read()["Tdie"])

    def test_990_pro_sustained_advisory_and_immediate_limits(self):
        rules = {}
        monitor = health.HealthMonitor(lambda: {"sensor_rules": rules})
        def sample(now, temp):
            row = health._row("ssd", "Samsung SSD 990 PRO 4TB", "Composite", temp, "°C", high=82, critical=85)
            health.composite_advisory(row, row["device"])
            with patch.object(health.time, "monotonic", return_value=now):
                monitor.observe([row], [])

        with patch.object(health, "notify", return_value=True) as notify:
            for t, v in [(0, 71), (10, 70), (20, 73), (100, 74), (120, 72), (140, 75)]:
                sample(t, v)
            notify.assert_not_called()
            sample(160, 71)
            sample(170, 72)
            self.assertEqual(notify.call_count, 1)
            self.assertEqual(notify.call_args.args[::2], ("SSD temperature advisory", "normal"))
            sample(180, 82)
            sample(190, 85)
            self.assertEqual(notify.call_count, 3)
            self.assertIn("Critical temperature", notify.call_args.args[1])
            rules["ssd"] = {"mode":"custom", "high":65}
            sample(200, 68)
            self.assertIn("High temperature", notify.call_args.args[1])
            rules["ssd"] = {"mode":"ignore"}
            sample(210, 90)
            self.assertEqual(notify.call_count, 4)

    def test_internal_nvme_channels_and_cached_smart_reports(self):
        probe = health._row("internal", "Drive", "Sensor 2", 76, "°C")
        probe["friendly"], probe["starting_limits"] = health.sensor_profile("nvme", "Sensor 2", "°C")
        self.assertIsNone(health.adjusted(probe, {})["high"])
        self.assertEqual(health.adjusted(probe, {"internal":{"mode":"custom", "high":75}})["alarm"], "High temperature")
        drive = dict(id="d", label="SSD", model="Samsung SSD 990 PRO 4TB", temp=71, high=82, critical=85,
                     updated=1000, issues={}, error_entries=0)
        monitor = health.HealthMonitor(lambda: {})
        with patch.object(health, "notify", return_value=True) as notify:
            for now in (1000, 1030, 1060):
                with patch.object(health.time, "time", return_value=now):
                    monitor.observe([probe], [drive])
            notify.assert_not_called()
            drive["updated"] = 1060
            with patch.object(health.time, "time", return_value=1060):
                monitor.observe([probe], [drive])
            notify.assert_called_once()

    def test_custom_limits_offset_ignore_and_restore(self):
        from happy_bot.ui_settings import validate_ui, merge_ui, UiSettingsError
        prefs = validate_ui({})
        own = {"mode":"custom", "high":87, "offset":2}
        prefs = validate_ui(merge_ui(prefs, {"sensor_rules":{"cpu":own, "fan":{"mode":"ignore"}}}))
        sensor = health._row("cpu", "Processor", "Package", 82, "°C", high=80, alarm="Hardware alarm")
        row = health.adjusted(sensor, prefs["sensor_rules"])
        self.assertEqual((row["value"], row["alarm"], row["recommended"]["high"]), (84, "", 80))
        self.assertEqual(health.adjusted(dict(sensor, value=86), prefs["sensor_rules"])["alarm"], "High temperature")
        self.assertIsNone(health.adjusted(dict(sensor, id="fan"), prefs["sensor_rules"])["value"])
        prefs = validate_ui(merge_ui(prefs, {"sensor_rules":{"cpu":None}}))
        self.assertEqual(prefs["sensor_rules"], {"fan":{"mode":"ignore"}})
        self.assertEqual(health.adjusted(sensor, prefs["sensor_rules"])["alarm"], "Hardware alarm")
        with self.assertRaises(UiSettingsError):
            validate_ui({"sensor_rules":{"cpu":{**own, "critical":70}}})

    def test_composite_reading_and_smart_share_an_ignore_rule(self):
        key = "temperature:nvme:test"
        drive = dict(id="drive", label="SSD", temp=81, high=80, critical=85, issues={"temperature":1},
                     error_entries=0, temperature_id=key)
        monitor = health.HealthMonitor(lambda: {"sensor_rules":{key:{"mode":"ignore"}}})
        with patch.object(health, "notify") as notify:
            monitor.observe([health._row(key, "SSD", "Composite", 82, "°C", high=80)], [drive])
            notify.assert_not_called()
            self.assertEqual(len(monitor.latest["sensors"]), 1)
            self.assertIsNone(monitor.latest["drives"][0]["temp"])

    def test_drive_error_step_and_temperature_offset(self):
        drive = dict(id="ssd", label="SSD", temp=45, high=60, critical=80, issues={}, error_entries=10)
        prefs = {"sensor_rules":{"smart:ssd":{"enabled":True,"error_step":3},
                                 "temperature:ssd":{"mode":"custom","offset":-2,"high":55}}}
        monitor = health.HealthMonitor(lambda: prefs)
        with patch.object(health, "notify", return_value=True) as notify:
            for count in (10, 11, 12, 13, 14):
                drive["error_entries"] = count
                monitor.observe([], [drive])
            notify.assert_called_once()
            self.assertEqual(monitor.latest["drives"][0]["temp"], 43)
            self.assertEqual(drive["temp"], 45)

    def test_alert_on_onset_recovery_and_counter_growth(self):
        prefs = {}
        monitor = health.HealthMonitor(lambda: prefs)
        sensor = health._row("board", "Board", "Ambient", 82, "°C", high=80)
        drive = dict(id="ssd", label="SSD", temp=None, issues={"Media errors": 1}, error_entries=7)
        with patch.object(health, "sensors", return_value=[sensor]), patch.object(health, "drive_health", return_value=[drive]), \
                patch.object(health, "notify", return_value=True) as notify:
            monitor.observe(**monitor.snapshot())
            self.assertEqual(notify.call_count, 2)
            monitor.observe(**monitor.snapshot())
            self.assertEqual(notify.call_count, 2)
            drive["error_entries"] = 8
            monitor.observe(**monitor.snapshot())
            self.assertEqual(notify.call_count, 3)
            sensor["alarm"] = ""
            monitor.observe(**monitor.snapshot())
            sensor["alarm"] = "High temperature"
            prefs["notify_smart"] = False
            drive["issues"]["Media errors"] = 2
            monitor.observe(**monitor.snapshot())
            self.assertEqual(notify.call_count, 4)
            self.assertEqual(notify.call_args.args[0], "Temperature alert")
