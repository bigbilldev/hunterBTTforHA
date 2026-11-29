"""Tests for the confirmed 16-byte FF8A countdown record."""

import unittest

from hunter_btt.protocol.notifications import decode_countdown


class CountdownDecoderTests(unittest.TestCase):
    def test_decodes_zone_one_minutes_and_seconds(self):
        payload = bytes.fromhex("08 01 00 00 00 00 00 00 00 00 00 06 2D 00 00 00")
        result = decode_countdown(payload)
        self.assertEqual(result.zone, 1)
        self.assertEqual(result.remaining_seconds, 405)
        self.assertTrue(result.running)

    def test_decodes_zone_two(self):
        payload = bytes.fromhex("08 02 00 00 00 00 00 00 00 00 00 00 0A 00 00 00")
        result = decode_countdown(payload)
        self.assertEqual(result.zone, 2)
        self.assertEqual(result.remaining_seconds, 10)

    def test_rejects_payload_with_wrong_length(self):
        with self.assertRaisesRegex(ValueError, "16 bytes"):
            decode_countdown(bytes(4))

    def test_zone_zero_is_unassigned_transition_report(self):
        payload = bytearray(16)
        payload[0] = 0x08
        payload[11] = 1
        payload[12] = 30
        result = decode_countdown(bytes(payload))
        self.assertEqual(result.zone, 0)
        self.assertEqual(result.remaining_seconds, 90)
        self.assertFalse(result.running)

    def test_rejects_invalid_zone(self):
        payload = bytearray(16)
        payload[1] = 3
        with self.assertRaisesRegex(ValueError, "active zone"):
            decode_countdown(bytes(payload))

    def test_rejects_invalid_seconds_field(self):
        payload = bytearray(16)
        payload[1] = 1
        payload[12] = 60
        with self.assertRaisesRegex(ValueError, "seconds field"):
            decode_countdown(bytes(payload))

    def test_zero_remaining_is_not_running(self):
        payload = bytearray(16)
        payload[1] = 2
        result = decode_countdown(bytes(payload))
        self.assertFalse(result.running)
        self.assertEqual(result.remaining_seconds, 0)


if __name__ == "__main__":
    unittest.main()
