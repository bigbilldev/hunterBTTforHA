"""Tests for the Android 6.1.49 native FF8A/FF8F countdown layouts."""

import unittest

from hunter_btt.protocol.notifications import decode_countdown, decode_notification
from hunter_btt.protocol.uuids import COUNTDOWN_UUID, ZONE2_COUNTDOWN_UUID


class NativeCountdownLayoutTests(unittest.TestCase):
    def test_manual_run_uses_offsets_9_to_11_and_characteristic_selects_zone(self):
        payload = bytes.fromhex(
            "00 00 00 00 00 00 00 00 00 00 09 59 00 00 00 08"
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
