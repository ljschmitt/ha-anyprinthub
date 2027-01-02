"""Offline contract tests. No HA, broker or account needed."""

import json
import unittest
from pathlib import Path

from custom_components.anyprinthub.capabilities import FUNCTIONS, RESIN, detect
from custom_components.anyprinthub.models import PRODUCTS, identify
from custom_components.anyprinthub.telemetry import job_readings, readings, report
from custom_components.anyprinthub.connection import MqttSession, Phase
from custom_components.anyprinthub.snapshot import Reading, project


class StatisticsTests(unittest.TestCase):
    def test_calendar_timezone_and_material_units(self):
        from datetime import timedelta, timezone
        from tempfile import TemporaryDirectory
        from custom_components.anyprinthub import archive

        with TemporaryDirectory() as folder:
            path = Path(folder) / "statistics.sqlite3"
            rows = [
                ("a", "1", None, dict(result="finished", date="2024-12-31T23:10:00+00:00",
                                      unit="kg", amount=0.1, minutes=60), None),
                ("a", "2", None, dict(result="cancelled", date="2024-11-18T12:00:00+00:00",
                                      unit="m", amount=120), None),
                ("a", "3", None, dict(result="failed", amount=7, unit="g", estimated=True), None),
                ("a", "4", None, dict(result="active", minutes=42), None),
                ("b", "5", None, dict(result="finished", minutes=10, unit="L", amount=0.1), None),
                ("b", "6", None, dict(result="finished", minutes=20, unit="mL", amount=5), None),
            ]
            archive.save(path, rows, {})
            resin = archive.statistics(path, "b", timezone.utc)["totals"]
            self.assertEqual(resin["resin_basis"], {"count": 2, "ml": 105, "minutes": 30})
            self.assertNotIn("cost_basis", resin)
            summary = archive.statistics(path, "a", timezone(timedelta(hours=1)))
            self.assertEqual(summary["results"], {"finished": 1, "failed": 1, "cancelled": 1})
            self.assertEqual(summary["totals"], dict(count=3, timed=1, minutes=60, grams=107, weighed=2, estimated=True,
                                                    cost_basis={"count": 1, "grams": 100, "minutes": 60}))
            self.assertEqual([m["count"] for m in summary["months"]], [0, 0, 0, 1, 0, 1])
            self.assertEqual(summary["months"][-1]["year"], 2025)
            self.assertEqual(summary["months"][-1]["grams"], 100)
            self.assertEqual(archive.statistics(path, "empty", timezone.utc)["months"], [])


class LifecycleTests(unittest.TestCase):
    def test_disconnect_reconnect_and_stale_callbacks(self):
        session = MqttSession()
        first = session.begin()
        self.assertFalse(session.ready)
        session.connected(first, accepted=True, subscriptions={1, 2})
        for packet in (3, 1, 1):
            session.acknowledged(first, packet, accepted=True)
            self.assertFalse(session.ready)
        session.acknowledged(first, 2, accepted=True)
        self.assertTrue(session.ready)
        session.disconnect(first)
        self.assertFalse(session.ready)
        second = session.begin()
        session.connected(second, accepted=True, subscriptions={1})
        session.acknowledged(first, 1, accepted=True)
        self.assertFalse(session.ready)
        session.acknowledged(second, 1, accepted=True)
        session.disconnect(first)
        self.assertTrue(session.ready)

    def test_refusal_or_missing_topics(self):
        for accepted, packets in [(True, set()), (False, {1}), (True, {1})]:
            session = MqttSession()
            attempt = session.begin()
            session.connected(attempt, accepted=accepted, subscriptions=packets)
            session.acknowledged(attempt, 1, accepted=False)
            session.acknowledged(attempt, 1, accepted=True)
            self.assertEqual(session.phase, Phase.REFUSED)

    def test_disconnect_before_all_acks(self):
        session = MqttSession()
        attempt = session.begin()
        session.connected(attempt, accepted=True, subscriptions={1})
        session.disconnect(attempt)
        session.acknowledged(attempt, 1, accepted=True)
        self.assertEqual(session.phase, Phase.OFFLINE)


class SnapshotTests(unittest.TestCase):
    def test_offline_and_unknown_never_replay_measurements(self):
        for state, expected in [("off", "offline"), ("unavailable", None), ("unknown", None)]:
            self.assertEqual(
                project({"printer_online": Reading(state), "job_progress": Reading("100")}),
                (expected, {}),
            )
        self.assertEqual(project({}), (None, {}))

    def test_only_real_capabilities(self):
        status, values = project({
            "printer_online": Reading("on"),
            "ace_current_temperature": Reading("22.7", "°C"),
            "job_state": Reading("leveling"),
            "job_progress": Reading("0", "%"),
            "ace_humidity": Reading("unknown"),
            "job_name": Reading("cube.gcode"),
            "total_material_used": Reading("2.7", "kg"),
        })
        self.assertEqual(status, "online")
        self.assertEqual(values, {
            "ace_temperature": 22.7, "ace_temperature_unit": "°C",
            "job_name": "cube.gcode", "job_state": "leveling", "progress": 0, "progress_unit": "%",
            "total_material_used": 2.7, "total_material_used_unit": "kg",
        })

    def test_invalid_firmware_values(self):
        for invalid in ("-1", "101", "NaN", "inf", "unknown", "invalid duration"):
            _, values = project({
                "printer_online": Reading("on"),
                "ace_humidity": Reading(invalid),
            })
            self.assertEqual(values, {})

    def test_hardware_and_statistics(self):
        _, data = project({
            "printer_online": Reading("on"),
            "build_plate_type": Reading("textured_pei"),
            "nozzle_material": Reading("brass"),
            "nozzle_diameter": Reading("0.4", "mm"),
            "print_count": Reading("10"),
            "total_print_time": Reading("320", "h"),
            "ace_humidity": Reading("37", "%"),
        })
        self.assertEqual(data["print_count"], 10)
        self.assertEqual(data["total_print_time_unit"], "h")
        self.assertEqual(data["ace_humidity"], 37)
        self.assertEqual(data["nozzle_diameter"], 0.4)
        self.assertEqual(data["build_plate_type"], "textured_pei")
        self.assertEqual(data["nozzle_material"], "brass")


class PackageTests(unittest.TestCase):
    def test_metadata(self):
        root = Path(__file__).resolve().parents[1]
        package = root / "custom_components" / "anyprinthub"
        manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], (root / "Version").read_text().strip())
        self.assertEqual(manifest["domain"], package.name)
        self.assertEqual(
            (package / "strings.json").read_bytes(),
            (package / "translations/en.json").read_bytes(),
        )
        self.assertFalse(any(
            path.suffix in {".key", ".pem", ".crt", ".pfx"} for path in package.rglob("*")
        ))


class ModelTests(unittest.TestCase):
    def test_all_reference_models_and_families(self):
        names = ("Kobra 2", "Kobra 2 Pro", "Kobra 2 Max", "Kobra 3", "Kobra 3 Combo",
                 "Kobra 3 Combo V2", "Kobra 3 Max", "Kobra S1", "Kobra S1 Max", "Kobra X",
                 "Photon Mono M5s", "Photon Mono M7 Pro", "Kobra 2 Plus", "Photon M3 Premium",
                 "Photon Mono M5", "Photon Mono M5s Pro", "Photon Mono M7", "Photon Mono M7 Max",
                 "Photon P1", "Photon P1 Max")
        self.assertEqual(set(PRODUCTS), set(names))
        for name in names:
            with self.subTest(model=name):
                profile = detect({"model": "Anycubic " + name, "name": "untrusted"})
                resin = name.startswith("Photon")
                self.assertEqual(profile.model.label, name)
                self.assertEqual(profile.model.technology, "resin" if resin else "fdm")
                self.assertTrue(profile.permits("job_progress"))
                self.assertEqual(profile.permits("curr_nozzle_temp", True), not resin)
                self.assertEqual(profile.permits("ace_spools", True), not resin)
                self.assertTrue(all(profile.permits(k) == resin for k in RESIN))
                self.assertFalse(profile.model.number)
        for name in names[-8:]:
            model = identify({"model": name})
            self.assertTrue(model.observation_only)
            self.assertEqual(model.number, "")
        self.assertTrue(identify({"model":"Photon Mono M7"}, {"model":"Photon Mono M7 Pro"}).conflict)
        self.assertEqual(identify({"model": "Anycubic M7 Pro"}).label, "Photon Mono M7 Pro")
        self.assertEqual(identify({"model": "ANYCUBIC  Kobra 3 V2 Combo"}).label, "Kobra 3 Combo V2")
        self.assertEqual(identify({"machine_type": 20023}).label, "Kobra 2 Max")
        self.assertEqual(identify({"machine_type": "20030"}).label, "Kobra X")
        self.assertEqual(identify({"machine_type": 20029}).label, "Kobra S1 Max")

    def test_name_fallback_decodes_only_and_user_name_cannot_select_a_model(self):
        self.assertFalse(identify({"name": "Anycubic Kobra X"}).codec)
        model = identify({"model": "Anycubic Kobra X"})
        self.assertFalse(model.number)
        row = {"device_status": 1, "multi_color_box": [{"id": -1, "slots": []}],
               "hardware_settings": {"diameter": 0.4}}
        _, attrs = project(readings(row, model.codec))
        self.assertEqual(attrs["nozzle_diameter"], 0.4)
        self.assertIn("material_rack_spools", attrs["filament"])
        s1 = identify({"model": "Kobra S1 Max"})
        self.assertEqual(job_readings({"print_time": 90}, s1.codec)["job_time_elapsed"].value, "1.5")

    def test_unknown_conflicting_and_malformed_device_evidence(self):
        for raw in (False, [], -42, 0, "test", {}, None):
            self.assertFalse(identify({"machine_type": raw}).number)
        future = detect({"model": "unverified", "machine_type": 29999})
        self.assertIsNone(future.model.label)
        self.assertTrue(future.permits("job_progress"))
        self.assertFalse(future.permits("curr_hotbed_temp"))
        self.assertTrue(future.permits("curr_hotbed_temp", True))
        self.assertEqual(detect({}, {"base": {"material_type": "Resin"}}).model.technology, "resin")
        mismatch = detect({"model": "Photon Mono M5s", "machine_type": 20030})
        self.assertTrue(mismatch.model.conflict)
        self.assertFalse(mismatch.model.codec)
        self.assertFalse(mismatch.permits("curr_nozzle_temp", True))
        self.assertTrue(identify({"machine_type": 20030}, {"machine_type": 20023}).conflict)

    def test_function_catalogue_firmware_and_private_fields(self):
        self.assertEqual(len(FUNCTIONS), 23)
        flags = list(FUNCTIONS) + [True, "2006", "bogus", 8888, "8888", None, [], {}, 22.1]
        row = {"model": "Kobra 3", "type_function_ids": flags, "version": {"firmware_version": "1.2.3"},
               "name": "private", "key": "private", "machine_mac": "private"}
        profile = detect(row)
        data = profile.describe({}, {}, True)
        self.assertEqual(data["functions"], list(FUNCTIONS.values()))
        self.assertEqual(data["unknown_functions"], 1)
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn("camera", data)
        self.assertNotIn("ace", data)
        self.assertEqual(detect({"model": "Kobra 3"}, previous=profile).functions, profile.functions)
        changed = detect({"model": "Kobra 3", "version": "1.2.4"}, previous=profile)
        self.assertIsNone(changed.functions)
        self.assertEqual(changed.model.firmware, "1.2.4")
        self.assertIsNone(identify({"version": {"firmware_version": "private"}}).firmware)
        self.assertEqual(detect({"type_function_ids": []}).functions, frozenset())
        self.assertEqual(detect({}, {"type_function_ids": ["22", "36"]}).functions, {22, 36})

    def test_reported_peripherals_and_offline(self):
        event = {"type": "peripherie", "action": "query", "state": "done",
                 "data": {"udisk": "0", "multiColorBox": 1, "camera": True, "usb_path": "private"}}
        values = report(event, "20030")
        profile = detect({"machine_type": 20030})
        details = profile.describe(values, {}, True)
        self.assertTrue(details["camera"] and details["ace"])
        self.assertFalse(details["usb"])
        self.assertNotIn("private", json.dumps(details))
        self.assertNotIn("usb", profile.describe(values, {}, False))
        self.assertFalse(report(dict(event, state="failed"), "20030"))
        self.assertFalse(report(dict(event, data={"camera": "unknown", "udisk": []}), "20030"))

    def test_kobra_x_material_layout_and_box_reports(self):
        rack = {"id": -1, "slots": []}
        first = {"id": 0, "slots": [], "model": "ACE Pro"}
        second = {"id": 1, "slots": [], "model_id": 40002}
        for boxes, count in (([rack], 4), ([first, rack], 7), ([second, rack, first], 11)):
            row = {"machine_type": 20030, "device_status": 1, "multi_color_box": boxes}
            detail = {"multi_color_box": rack}
            profile = detect(row, detail)
            values = readings(row, profile.model.codec)
            info = profile.describe(values, project(values)[1], True)
            self.assertEqual(info["slots"], count)
            self.assertEqual(len(info["units"]), len(boxes) - 1)
            self.assertEqual(info["holder"], "internal")
        self.assertEqual(info["units"], {"0": "ace_1_pro", "1": "ace_2_pro"})
        self.assertEqual(detect({"multi_color_box": [second]}).boxes, ((1, "40002"),))

    def test_resin_excludes_placeholder_filament_and_keeps_real_zero(self):
        profile = detect({"material_type": "Resin"})
        values = readings({"device_status": 1, "parameter": {"curr_nozzle_temp": 0},
                           "multi_color_box": [{"id": 0, "slots": []}]}, "")
        values.update(job_readings({"settings": {"settings": {"off_time": 0, "on_time": 2.5},
                                                "model_hight": 45}}, ""))
        attrs = project(profile.filter_values(values))[1]
        self.assertNotIn("nozzle_temperature", attrs)
        self.assertNotIn("filament", attrs)
        self.assertEqual(attrs["job_off_time"], 0)
        self.assertEqual(attrs["job_on_time"], 2.5)
        self.assertEqual(attrs["job_model_height_unit"], "mm")
        self.assertNotIn("job_on_time", detect({"material_type": "Filament"}).filter_values(values))
