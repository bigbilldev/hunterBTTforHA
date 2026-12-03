"""Tests for per-zone manual runtime number entities."""

import unittest

from hunter_btt.number import minutes_to_seconds, runtime_zones_for_zone_count


class ManualRuntimeNumberTests(unittest.TestCase):
    def test_single_zone_controller_exposes_only_zone_one_setting(self):
        self.assertEqual(runtime_zones_for_zone_count(1), (1,))

    def test_two_zone_controller_exposes_both_settings(self):
        self.assertEqual(runtime_zones_for_zone_count(2), (1, 2))

    def test_minutes_are_converted_to_seconds(self):
        self.assertEqual(minutes_to_seconds(1), 60)
        self.assertEqual(minutes_to_seconds(10), 600)
        self.assertEqual(minutes_to_seconds(60), 3600)


if __name__ == "__main__":
    unittest.main()
