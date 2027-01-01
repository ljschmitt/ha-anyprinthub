"""Offline contract tests. No HA, broker or account needed."""

import json
import unittest
from pathlib import Path

from custom_components.anyprinthub.connection import MqttSession, Phase
from custom_components.anyprinthub.snapshot import Reading, project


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
