"""Unit tests for the captured second-generation manual BLE transactions."""

import asyncio
import unittest

from bleak.exc import BleakError

from hunter_btt.bluetooth.transaction import (
    HunterTransactionEngine,
    TransactionError,
    TransactionWriteNotPermitted,
    build_start_arm_packet,
    build_stop_packet,
    build_zone_duration_packet,
)
from hunter_btt.protocol.generation import HunterGeneration
from hunter_btt.protocol.second_generation import parse_ff83
from hunter_btt.protocol.uuids import (
    COMMAND_UUID,
    TIME_UUID,
    ZONE1_CONFIG_UUID,
    ZONE2_CONFIG_UUID,
    ZONE_COUNTDOWN_UUIDS,
    NOTIFY_UUID,
)


class FakeClient:
    def __init__(self, write_error=None):
        self.writes = []
        self.write_error = write_error
        self.on_write = None

    def characteristic_handle(self, uuid):
        return 31 if uuid == ZONE1_CONFIG_UUID else 25

    async def write(self, uuid, payload, response=None):
        self.writes.append((uuid, bytes(payload), response))
        if self.write_error is not None:
            raise self.write_error
        if self.on_write is not None:
            await self.on_write(uuid, bytes(payload))


class FakeConnection:
    def __init__(self, write_error=None):
        self.client = FakeClient(write_error=write_error)
        self.ensure_calls = 0
        self.reconnect_calls = 0

    async def ensure_connection(self):
        self.ensure_calls += 1

    async def reconnect(self):
        self.reconnect_calls += 1


class DurationPacketTests(unittest.TestCase):
    def test_captured_ten_second_packet(self):
        self.assertEqual(
            build_zone_duration_packet(10),
            bytes.fromhex("04 01 7f ff ff ff ff 00 ff ff ff 00 00 0a 00 1e 00"),
        )

    def test_pcap_captured_ten_minute_packet(self):
        # Android capture: FF86 Write Request followed by a successful
        # Write Response; countdown notification starts at 09:59.
        self.assertEqual(
            build_zone_duration_packet(600),
            bytes.fromhex(
                "04 01 7f ff ff ff ff 00 ff ff ff 00 0a 00 00 1e 00"
            ),
        )

    def test_captured_thirty_five_second_packet(self):
        self.assertEqual(
            build_zone_duration_packet(35),
            bytes.fromhex("04 01 7f ff ff ff ff 00 ff ff ff 00 00 23 00 1e 00"),
        )

    def test_duration_hour_minute_second_fields(self):
        self.assertEqual(
            build_zone_duration_packet(600)[11:14],
            bytes((0, 10, 0)),
        )
        self.assertEqual(
            build_zone_duration_packet(3600)[11:14],
            bytes((1, 0, 0)),
        )

    def test_rejects_invalid_duration(self):
        for runtime in (0, -1, 3601):
            with self.subTest(runtime=runtime):
                with self.assertRaises(TransactionError):
                    build_zone_duration_packet(runtime)

    def test_arm_and_stop_payloads_match_capture(self):
        self.assertEqual(
            build_start_arm_packet(1, 10),
            bytes.fromhex("01 00 01 01 01 01 01 00 00 00 00 00"),
        )
        self.assertEqual(
            build_start_arm_packet(2, 10),
            bytes.fromhex("01 00 01 01 00 01 01 01 00 00 00 00"),
        )
        self.assertEqual(
            build_stop_packet(),
            bytes.fromhex("01 00 01 01 00 01 01 00 00 00 00 00"),
        )


class TransactionSequenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connection = FakeConnection()
        self.engine = HunterTransactionEngine(self.connection)
        self.engine.set_generation(HunterGeneration.SECOND)
        self.engine.set_ff83_config(
            parse_ff83(bytes.fromhex("01 00 01 01 00 01 01 00 00 00 00 00"))
        )

        self.requested_runtime = 0
        self.requested_zone = 1

        async def emit_confirmation(uuid, payload):
            if uuid in (ZONE1_CONFIG_UUID, ZONE2_CONFIG_UUID):
                hours, minutes, seconds = payload[11:14]
                self.requested_runtime = hours * 3600 + minutes * 60 + seconds
                self.requested_zone = 1 if uuid == ZONE1_CONFIG_UUID else 2
                return
            if uuid != COMMAND_UUID:
                return
            if payload in (
                bytes.fromhex("01 00 01 01 01 01 01 00 00 00 00 00"),
                bytes.fromhex("01 00 01 01 00 01 01 01 00 00 00 00"),
            ):
                # Emit an empty/non-runtime frame followed by the requested
                # zone's valid countdown so the transaction exercises filtering.
                async def emit_countdowns():
                    await asyncio.sleep(0.01)
                    countdown_uuid = ZONE_COUNTDOWN_UUIDS[self.requested_zone]
                    await self.engine.notification(countdown_uuid, bytes(16))
                    await asyncio.sleep(0.01)
                    remaining = max(1, self.requested_runtime - 1)
                    remaining_hours, remainder = divmod(remaining, 3600)
                    remaining_minutes, remaining_seconds = divmod(remainder, 60)
                    countdown_payload = bytearray(16)
                    countdown_payload[0] = 8  # native manual-run type
                    countdown_payload[10] = remaining_hours
                    countdown_payload[11] = remaining_minutes
                    countdown_payload[12] = remaining_seconds
                    await self.engine.notification(
                        countdown_uuid,
                        bytes(countdown_payload),
                    )

                asyncio.create_task(emit_countdowns())
                status_payload = bytearray.fromhex(
                    "01 00 01 01 01 00 01 01 00 00 05 01 80 00"
                )
                if self.requested_zone == 2:
                    status_payload[10] = 0x01
                    status_payload[11] = 0x05
                await self.engine.notification(NOTIFY_UUID, bytes(status_payload))
            elif payload[2:4] == bytes((1, 1)) and payload[4] == 0 and payload[7] == 0:
                await self.engine.notification(
                    NOTIFY_UUID,
                    bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00"),
                )

        self.connection.client.on_write = emit_confirmation

    async def test_zone_one_start_writes_duration_then_arm(self):
        await self.engine.start_zone(1, 35)
        self.assertEqual(
            self.connection.client.writes,
            [
                (
                    ZONE1_CONFIG_UUID,
                    bytes.fromhex(
                        "04 01 7f ff ff ff ff 00 ff ff ff 00 00 23 00 1e 00"
                    ),
                    True,
                ),
                (
                    COMMAND_UUID,
                    bytes.fromhex("01 00 01 01 01 01 01 00 00 00 00 00"),
                    True,
                ),
            ],
        )

    async def test_start_accepts_ff82_09_active_state(self):
        async def emit_ff82_09(uuid, payload):
            if uuid in (ZONE1_CONFIG_UUID, ZONE2_CONFIG_UUID):
                hours, minutes, seconds = payload[11:14]
                self.requested_runtime = hours * 3600 + minutes * 60 + seconds
                return
            if uuid != COMMAND_UUID or payload not in (
                bytes.fromhex("01 00 01 01 01 01 01 00 00 00 00 00"),
                bytes.fromhex("01 00 01 01 00 01 01 01 00 00 00 00"),
            ):
                return

            remaining = max(1, self.requested_runtime - 1)
            hours, remainder = divmod(remaining, 3600)
            minutes, seconds = divmod(remainder, 60)
            countdown = bytearray(16)
            countdown[0] = 8
            countdown[10:13] = bytes((hours, minutes, seconds))
            await self.engine.notification(ZONE_COUNTDOWN_UUIDS[1], bytes(countdown))
            await self.engine.notification(
                NOTIFY_UUID,
                bytes.fromhex("01 00 01 01 00 01 01 01 00 00 09 01 80 00"),
            )

        self.connection.client.on_write = emit_ff82_09
        await self.engine.start_zone(1, 35)

    async def test_zone_two_uses_ff8f_countdown_channel_and_native_manual_fields(self):
        await self.engine.start_zone(2, 10)
        countdown_writes = [
            item for item in self.connection.client.writes
            if item[0] == ZONE2_CONFIG_UUID
        ]
        self.assertEqual(len(countdown_writes), 1)
        self.assertEqual(
            self.engine._notification_sequence.get(ZONE_COUNTDOWN_UUIDS[2]),
            2,
        )
        self.assertEqual(
            self.engine._notification_sequence.get(ZONE_COUNTDOWN_UUIDS[1], 0),
            0,
        )

    async def test_zone_countdown_is_not_enough_without_ff82_active_state(self):
        async def emit_countdown_without_active_ff82(uuid, payload):
            if uuid in (ZONE1_CONFIG_UUID, ZONE2_CONFIG_UUID):
                hours, minutes, seconds = payload[11:14]
                self.requested_runtime = hours * 3600 + minutes * 60 + seconds
                return
            if uuid != COMMAND_UUID or payload not in (
                bytes.fromhex("01 00 01 01 01 01 01 00 00 00 00 00"),
                bytes.fromhex("01 00 01 01 00 01 01 01 00 00 00 00"),
            ):
                return

            remaining = max(1, self.requested_runtime - 1)
            hours, remainder = divmod(remaining, 3600)
            minutes, seconds = divmod(remainder, 60)
            countdown = bytearray(16)
            countdown[0] = 8
            countdown[10:13] = bytes((hours, minutes, seconds))
            await self.engine.notification(ZONE_COUNTDOWN_UUIDS[1], bytes(countdown))
            # Fresh FF82 still reports both zones stopped.
            await self.engine.notification(
                NOTIFY_UUID,
                bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00"),
            )

        self.connection.client.on_write = emit_countdown_without_active_ff82
        with self.assertRaisesRegex(
            TransactionError,
            "FF82 did not confirm Zone 1 running",
        ):
            await self.engine.start_zone(1, 600)

    async def test_zone_two_start_uses_zone_two_config(self):
        await self.engine.start_zone(2, 10)
        self.assertEqual(
            self.connection.client.writes[0][0],
            ZONE2_CONFIG_UUID,
        )
        self.assertEqual(self.connection.client.writes[1][0], COMMAND_UUID)
        self.assertEqual(
            self.connection.client.writes[1][1],
            bytes.fromhex("01 00 01 01 00 01 01 01 00 00 00 00"),
        )


    async def test_stop_preempts_start_waiting_for_zone_countdown(self):
        async def suppress_start_confirmation_and_confirm_stop(uuid, payload):
            if uuid == COMMAND_UUID and payload[2:4] == bytes((1, 1)) and payload[4] == 0 and payload[7] == 0:
                await self.engine.notification(
                    NOTIFY_UUID,
                    bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00"),
                )

        self.connection.client.on_write = (
            suppress_start_confirmation_and_confirm_stop
        )
        start_task = asyncio.create_task(self.engine.start_zone(2, 10))

        # Wait until ARM has been written and START is waiting for Zone 2's FF8F countdown.
        for _ in range(100):
            if any(
                uuid == COMMAND_UUID and payload == bytes.fromhex(
                    "01 00 01 01 00 01 01 01 00 00 00 00"
                )
                for uuid, payload, _ in self.connection.client.writes
            ):
                break
            await asyncio.sleep(0.001)
        else:
            self.fail("START ARM write was not issued")

        await asyncio.wait_for(self.engine.stop(), timeout=0.5)
        with self.assertRaisesRegex(TransactionError, "preempted by STOP"):
            await asyncio.wait_for(start_task, timeout=0.5)

        command_writes = [
            payload
            for uuid, payload, _ in self.connection.client.writes
            if uuid == COMMAND_UUID
        ]
        self.assertEqual(
            command_writes,
            [
                bytes.fromhex("01 00 01 01 00 01 01 01 00 00 00 00"),
                bytes.fromhex("01 00 01 01 00 01 01 00 00 00 00 00"),
            ],
        )

    async def test_stop_is_one_ff83_write(self):
        await self.engine.stop()
        self.assertEqual(
            self.connection.client.writes,
            [
                (
                    COMMAND_UUID,
                    bytes.fromhex("01 00 01 01 00 01 01 00 00 00 00 00"),
                    True,
                )
            ],
        )

    async def test_ff83_stop_logs_write_lifecycle_without_notification_dumps(self):
        with self.assertLogs(
            "hunter_btt.bluetooth.transaction",
            level="INFO",
        ) as captured:
            await self.engine.stop()

        output = "\n".join(captured.output)
        self.assertIn("Hunter FF83 write begin", output)
        self.assertIn("write_id=1", output)
        self.assertIn("command=FF83_STATE", output)
        self.assertIn("payload=01 00 01 01 00 01 01 00 00 00 00 00", output)
        self.assertIn("Hunter FF83 write completed", output)
        self.assertNotIn("notification cached", output)
        self.assertNotIn("last_ff83_write_id", output)

    async def test_att_write_not_permitted_fails_without_retry_or_reconnect(self):
        self.connection.client.write_error = BleakError(
            "handle=31 error=3 description=Write not permitted"
        )

        with self.assertRaisesRegex(
            TransactionError,
            "ATT 0x03 Write Not Permitted",
        ):
            await self.engine.start_zone(1, 10)

        self.assertEqual(len(self.connection.client.writes), 1)
        self.assertEqual(self.connection.reconnect_calls, 0)
        self.assertEqual(self.connection.client.writes[0][2], True)


    async def test_ff84_att_write_not_permitted_is_not_retried(self):
        self.connection.client.write_error = BleakError(
            "handle=27 error=3 description=Write not permitted"
        )

        with self.assertRaises(TransactionWriteNotPermitted):
            await self.engine.write(
                TIME_UUID,
                bytes.fromhex("07 ea 08 03 0c 0f 22 01"),
                response=True,
            )

        self.assertEqual(len(self.connection.client.writes), 1)
        self.assertEqual(self.connection.reconnect_calls, 0)
        self.assertEqual(self.connection.client.writes[0][0], TIME_UUID)

    async def test_transport_errors_invalidate_session_without_transport_only_retry(self):
        self.connection.client.write_error = BleakError("temporary transport failure")

        with self.assertRaises(TransactionError):
            await self.engine.start_zone(1, 10)

        # A failed write may already have reached the controller. The engine
        # must not replay it or reconnect without manager initialization.
        self.assertEqual(len(self.connection.client.writes), 1)
        self.assertEqual(self.connection.reconnect_calls, 0)
        self.assertIsNone(self.engine._ff83_config)

    async def test_invalid_zone_does_not_write(self):
        with self.assertRaises(TransactionError):
            await self.engine.start_zone(3, 10)
        self.assertEqual(self.connection.client.writes, [])

    async def test_non_second_generation_is_blocked(self):
        self.engine.set_generation(HunterGeneration.FIRST)
        with self.assertRaises(TransactionError):
            await self.engine.start_zone(1, 10)
        with self.assertRaises(TransactionError):
            await self.engine.stop()
        self.assertEqual(self.connection.client.writes, [])


if __name__ == "__main__":
    unittest.main()
