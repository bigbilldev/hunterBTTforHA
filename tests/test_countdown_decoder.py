"""Tests for the native 16-byte FF8A/FF8F countdown record."""

import unittest

from hunter_btt.protocol.notifications import decode_countdown


class CountdownDecoderTests(unittest.TestCase):
    def test_decodes_zone_one_manual_minutes_and_seconds(self):
        payload = bytes.fromhex("00 00 00 00 00 00 00 00 00 00 06 2D 00 00 00 08")
        result = decode_countdown(payload, zone=1)
        self.assertEqual(result.zone, 1)
        self.assertEqual(result.remaining_seconds, 405)
        self.assertTrue(result.running)
        self.assertEqual(result.mode_type, 8)

    def test_decodes_zone_two_manual_countdown(self):
        payload = bytes.fromhex("00 00 00 00 00 00 00 00 00 00 00 0A 00 00 00 08")
        result = decode_countdown(payload, zone=2)
        self.assertEqual(result.zone, 2)
        self.assertEqual(result.remaining_seconds, 10)

    def test_rejects_payload_with_wrong_length(self):
        with self.assertRaisesRegex(ValueError, "16 bytes"):
            decode_countdown(bytes(4))

    def test_rejects_invalid_zone(self):
        with self.assertRaisesRegex(ValueError, "zone"):
            decode_countdown(bytes(16), zone=3)

    def test_rejects_invalid_seconds_field(self):
        payload = bytearray(16)
        payload[11] = 60
        payload[15] = 8
        with self.assertRaisesRegex(ValueError, "HMS"):
            decode_countdown(bytes(payload))

    def test_zero_remaining_is_not_running(self):
        payload = bytearray(16)
        payload[15] = 8
        result = decode_countdown(bytes(payload), zone=2)
        self.assertFalse(result.running)
        self.assertEqual(result.remaining_seconds, 0)

    def test_type_32_is_non_runtime(self):
        payload = bytearray(16)
        payload[15] = 32
        result = decode_countdown(bytes(payload), zone=1)
        self.assertFalse(result.running)
        self.assertEqual(result.remaining_seconds, 0)


if __name__ == "__main__":
    unittest.main()
