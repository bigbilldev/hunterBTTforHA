"""Tests for Home Assistant runtime display units."""

import unittest
from types import SimpleNamespace

from hunter_btt.number import HunterRuntimeNumber, minutes_to_seconds

from hunter_btt.sensor import HunterSensor, SENSORS, format_duration, format_valve_state


class RuntimeUnitTests(unittest.TestCase):
    def test_duration_formats_minutes_and_seconds(self):
        self.assertEqual(format_duration(600), "10:00")
        self.assertEqual(format_duration(90), "01:30")
        self.assertEqual(format_duration(1), "00:01")
        self.assertEqual(format_duration(3600), "60:00")

    def test_ff82_09_formats_as_open(self):
        self.assertEqual(format_valve_state(0x09), "Open")

    def test_controller_valve_state_formats_open_closed_and_unknown(self):
        self.assertEqual(format_valve_state(0x05), "Open")
        self.assertEqual(format_valve_state(0x01), "Closed")
        self.assertEqual(format_valve_state(None), "Unknown")
        self.assertEqual(format_valve_state(0x17), "Unknown")

    def test_per_zone_valve_sensor_exposes_raw_ff82_code(self):
        entity = SimpleNamespace(
            entity_description=next(
                item for item in SENSORS if item.value_key == "zone1_valve_state"
            ),
            coordinator=SimpleNamespace(data={"zone1_valve_state": 0x05}),
        )
        self.assertEqual(HunterSensor.native_value.fget(entity), "Open")
        self.assertEqual(
            HunterSensor.extra_state_attributes.fget(entity),
            {"ff82_state_code": 0x05},
        )

    def test_manual_runtime_sensor_exposes_minutes(self):
        entity = SimpleNamespace(
            entity_description=next(
                item for item in SENSORS if item.value_key == "runtime"
            ),
            coordinator=SimpleNamespace(zone_runtime=lambda zone: 900),
        )
        self.assertEqual(HunterSensor.native_value.fget(entity), "15:00")

    def test_zone_end_time_sensor_exposes_timestamp(self):
        entity = SimpleNamespace(
            entity_description=next(
                item for item in SENSORS if item.key == "zone1_end_time"
            ),
            coordinator=SimpleNamespace(zone_deadline=lambda zone: 1_700_000_000),
        )
        value = HunterSensor.native_value.fget(entity)
        self.assertEqual(value.timestamp(), 1_700_000_000)

    def test_number_entity_exposes_manual_runtime_in_minutes(self):
        entity = SimpleNamespace(
            _zone=1,
            coordinator=SimpleNamespace(zone_runtime=lambda zone: 1200),
        )
        self.assertEqual(HunterRuntimeNumber.native_value.fget(entity), 20)

    def test_invalid_seconds_value_is_not_displayed(self):
        self.assertIsNone(format_duration(None))
        self.assertIsNone(format_duration(True))
        self.assertIsNone(format_duration("600"))
        self.assertIsNone(format_duration(-1))

    def test_minutes_are_converted_to_seconds_for_ble_commands(self):
        self.assertEqual(minutes_to_seconds(10), 600)
        self.assertEqual(minutes_to_seconds(1), 60)
        self.assertEqual(minutes_to_seconds(60), 3600)

    def test_home_assistant_entities_advertise_minutes(self):
        self.assertIsNone(SENSORS[1].native_unit_of_measurement)
        self.assertIsNone(SENSORS[2].native_unit_of_measurement)

        # Home Assistant wraps _attr_* class attributes in descriptors.
        # Assert the public entity properties on a real entity instance.
        coordinator = SimpleNamespace(
            address="00:11:22:33:44:55",
            name="Hunter BTT201",
        )
        entity = HunterRuntimeNumber(coordinator)

        self.assertEqual(entity.native_unit_of_measurement, "min")
        self.assertEqual(entity.native_max_value, 60)


if __name__ == "__main__":
    unittest.main()
