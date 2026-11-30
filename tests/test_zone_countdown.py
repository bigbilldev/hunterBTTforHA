"""Deterministic tests for independent monotonic zone countdowns."""

import unittest

from hunter_btt.countdown import ZoneCountdown


class FakeClock:
    def __init__(self, initial=100.0):
        self.now = initial

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class ZoneCountdownTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.wall_clock = FakeClock(initial=1_700_000_000.0)
        self.zone1 = ZoneCountdown(clock=self.clock, wall_clock=self.wall_clock)
        self.zone2 = ZoneCountdown(clock=self.clock, wall_clock=self.wall_clock)

    def test_zones_count_down_independently(self):
        self.zone1.start(120)
        self.zone2.start(45)
        self.clock.advance(10)
        self.assertEqual(self.zone1.remaining_seconds(), 110)
        self.assertEqual(self.zone2.remaining_seconds(), 35)

    def test_synchronize_corrects_deadline(self):
        self.zone1.start(120)
        self.clock.advance(10)
        self.wall_clock.advance(10)
        self.zone1.synchronize(405)
        self.assertEqual(self.zone1.remaining_seconds(), 405)

    def test_publishes_wall_clock_deadline(self):
        self.zone1.start(120)
        self.assertEqual(
            self.zone1.deadline_timestamp,
            1_700_000_120.0,
        )
        self.clock.advance(15)
        self.wall_clock.advance(15)
        self.assertEqual(
            self.zone1.deadline_timestamp,
            1_700_000_120.0,
        )

    def test_zone_stop_does_not_stop_other_zone(self):
        self.zone1.start(60)
        self.zone2.start(30)
        self.zone1.stop()
        self.assertEqual(self.zone1.remaining_seconds(), 0)
        self.assertEqual(self.zone2.remaining_seconds(), 30)

    def test_countdown_expires_using_monotonic_clock(self):
        self.zone1.start(5)
        self.clock.advance(5)
        self.assertEqual(self.zone1.remaining_seconds(), 0)
        self.assertIsNone(self.zone1.deadline)
        self.assertIsNone(self.zone1.deadline_timestamp)

    def test_invalid_durations_are_rejected(self):
        for value in (0, -1, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.zone1.start(value)

    def test_zero_sync_stops_countdown(self):
        self.zone1.start(20)
        self.zone1.synchronize(0)
        self.assertEqual(self.zone1.remaining_seconds(), 0)


if __name__ == "__main__":
    unittest.main()
