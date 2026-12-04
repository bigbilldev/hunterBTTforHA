"""Deterministic tests for independent monotonic zone countdowns."""

import unittest

from hunter_btt.countdown import ZoneCountdown
from hunter_btt.protocol.notifications import decode_countdown, decode_notification
from hunter_btt.protocol.uuids import COUNTDOWN_UUID, ZONE2_COUNTDOWN_UUID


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


class NativeCountdownLayoutTests(unittest.TestCase):
    def test_manual_run_uses_offsets_9_to_11_and_characteristic_selects_zone(self):
        payload = bytes.fromhex(
            "00 00 00 00 00 00 00 00 00 00 09 3B 00 00 00 08"
        )
        zone1 = decode_countdown(payload, zone=1)
        zone2 = decode_countdown(payload, zone=2)
        self.assertEqual(zone1.zone, 1)
        self.assertEqual(zone2.zone, 2)
        self.assertEqual(zone1.mode_type, 8)
        self.assertEqual(zone1.remaining_seconds, 599)
        self.assertEqual(zone2.remaining_seconds, 599)

    def test_timer_run_uses_offsets_12_to_14(self):
        payload = bytearray(16)
        payload[12:15] = bytes((0, 9, 59))
        payload[15] = 1
        self.assertEqual(decode_countdown(bytes(payload), zone=2).remaining_seconds, 599)

    def test_cycling_run_uses_offsets_0_to_2(self):
        payload = bytearray(16)
        payload[0:3] = bytes((0, 1, 15))
        payload[15] = 2
        self.assertEqual(decode_countdown(bytes(payload), zone=1).remaining_seconds, 75)

    def test_cycling_soak_uses_offsets_3_to_5(self):
        payload = bytearray(16)
        payload[3:6] = bytes((0, 2, 30))
        payload[15] = 4
        self.assertEqual(decode_countdown(bytes(payload), zone=1).remaining_seconds, 150)

    def test_external_manual_uses_offsets_6_to_8(self):
        payload = bytearray(16)
        payload[6:9] = bytes((0, 3, 10))
        payload[15] = 16
        self.assertEqual(decode_countdown(bytes(payload), zone=2).remaining_seconds, 190)

    def test_type_32_is_non_runtime_frame(self):
        payload = bytearray(16)
        payload[15] = 32
        decoded = decode_countdown(bytes(payload), zone=2)
        self.assertFalse(decoded.running)
        self.assertEqual(decoded.remaining_seconds, 0)

    def test_seconds_and_minutes_are_validated(self):
        payload = bytearray(16)
        payload[9:12] = bytes((0, 0, 60))
        payload[15] = 8
        with self.assertRaisesRegex(ValueError, "HMS"):
            decode_countdown(bytes(payload), zone=1)

    def test_characteristic_dispatch_assigns_zone_without_reading_payload_byte_1(self):
        payload = bytearray(16)
        payload[1] = 59  # cmRunMinute, not a zone number
        payload[9:12] = bytes((0, 0, 8))
        payload[15] = 8
        zone1 = decode_notification(COUNTDOWN_UUID, bytes(payload))
        zone2 = decode_notification(ZONE2_COUNTDOWN_UUID, bytes(payload))
        self.assertEqual(zone1.zone, 1)
        self.assertEqual(zone2.zone, 2)
        self.assertEqual(zone1.remaining_seconds, 8)
        self.assertEqual(zone2.remaining_seconds, 8)

    def test_rejects_wrong_payload_length_and_zone(self):
        with self.assertRaisesRegex(ValueError, "16 bytes"):
            decode_countdown(bytes(15), zone=1)
        with self.assertRaisesRegex(ValueError, "zone"):
            decode_countdown(bytes(16), zone=3)


if __name__ == "__main__":
    unittest.main()
