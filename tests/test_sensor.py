"""Tests for Home Assistant sensor value formatting."""

import unittest
from datetime import timezone

from hunter_btt.sensor import (
    format_deadline,
    sensors_for_zone_count,
    validated_battery_level,
)


class BatteryLevelSensorTests(unittest.TestCase):
    def test_accepts_valid_percentage_values(self):
        for value in (0, 1, 50, 100):
            with self.subTest(value=value):
                self.assertEqual(validated_battery_level(value), value)

    def test_rejects_diagnostic_or_out_of_range_values(self):
        for value in (None, True, False, -1, 101, b"\x50", {"battery": 80}, "80"):
            with self.subTest(value=value):
                self.assertIsNone(validated_battery_level(value))


class DeadlineSensorTests(unittest.TestCase):
    def test_formats_unix_deadline_as_utc_datetime(self):
        result = format_deadline(1_700_000_000)
        self.assertIsNotNone(result)
        self.assertEqual(result.tzinfo, timezone.utc)
        self.assertEqual(result.timestamp(), 1_700_000_000)

    def test_rejects_invalid_deadline_values(self):
        for value in (None, True, False, "1700000000", float("inf")):
            with self.subTest(value=value):
                self.assertIsNone(format_deadline(value))


class SensorZoneCapabilityTests(unittest.TestCase):
    def test_single_zone_controller_does_not_create_zone_2_sensor(self):
        keys = {description.key for description in sensors_for_zone_count(1)}
        self.assertIn("zone1_valve_state", keys)
        self.assertIn("zone1_end_time", keys)
        self.assertIn("runtime", keys)
        self.assertNotIn("remaining_time", keys)
        self.assertNotIn("zone2_valve_state", keys)
        self.assertNotIn("zone2_end_time", keys)

    def test_two_zone_controller_creates_both_zone_sensors(self):
        keys = {description.key for description in sensors_for_zone_count(2)}
        self.assertIn("zone1_valve_state", keys)
        self.assertIn("zone2_valve_state", keys)
        self.assertIn("zone1_end_time", keys)
        self.assertIn("zone2_end_time", keys)
        runtime_descriptions = [
            description for description in sensors_for_zone_count(2)
            if description.value_key == "runtime"
        ]
        self.assertEqual(
            [(description.zone, description.name) for description in runtime_descriptions],
            [(1, "Manual Runtime"), (2, "Zone 2 Manual Runtime")],
        )
        self.assertNotIn("remaining_time", keys)


if __name__ == "__main__":
    unittest.main()
