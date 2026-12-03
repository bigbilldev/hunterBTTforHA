"""Unit tests for the captured second-generation manual BLE transactions."""

import asyncio
import unittest

from bleak.exc import BleakError

from hunter_btt.bluetooth.transaction import (
    HunterTransactionEngine,
    START_ARM_PACKET,
    STOP_PACKET,
    TransactionError,
    TransactionWriteNotPermitted,
    build_start_arm_packet,
    build_stop_packet,
    build_zone_duration_packet,
)
from hunter_btt.protocol.generation import HunterGeneration
from hunter_btt.protocol.uuids import (
    COMMAND_UUID,
    TIME_UUID,
    ZONE1_CONFIG_UUID,
    ZONE2_CONFIG_UUID,
    COUNTDOWN_UUID,
    NOTIFY_UUID,
)


class FakeClient:
    def __init__(self, write_error=None):
        self.writes = []
        self.write_error = write_error
        self.on_write = None
        self.read_values = {}
        self.reads = []

    async def read(self, uuid):
        self.reads.append(uuid)
        return self.read_values[uuid]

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
            bytes.fromhex("01 00 01 01 01 01 01 00 00 00 00 00"),
        )
        self.assertEqual(
            build_stop_packet(),
            bytes.fromhex("01 00 02 01 00 02 01 00 00 00 00 00"),
        )


class TransactionSequenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connection = FakeConnection()
        self.engine = HunterTransactionEngine(self.connection)
        self.engine.set_generation(HunterGeneration.SECOND)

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
            if payload == START_ARM_PACKET:
                # Real devices can emit an unassigned zone-0 report before
                # the requested zone's countdown confirmation. Schedule the
                # notifications after the ARM write returns so the transaction
                # waiter observes them in order.
                async def emit_countdowns():
                    await asyncio.sleep(0.01)
                    await self.engine.notification(COUNTDOWN_UUID, bytes(16))
                    await asyncio.sleep(0.01)
                    remaining = max(1, self.requested_runtime - 1)
                    remaining_minutes, remaining_seconds = divmod(remaining, 60)
                    countdown_payload = bytearray(16)
                    countdown_payload[0] = 0x08
                    countdown_payload[1] = self.requested_zone
                    countdown_payload[11] = remaining_minutes
                    countdown_payload[12] = remaining_seconds
                    await self.engine.notification(
                        COUNTDOWN_UUID,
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
            elif payload == STOP_PACKET:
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
            if uuid != COMMAND_UUID or payload != START_ARM_PACKET:
                return

            remaining = max(1, self.requested_runtime - 1)
            minutes, seconds = divmod(remaining, 60)
            countdown = bytearray(16)
            countdown[0] = 0x08
            countdown[1] = 1
            countdown[11] = minutes
            countdown[12] = seconds
            await self.engine.notification(COUNTDOWN_UUID, bytes(countdown))
            await self.engine.notification(
                NOTIFY_UUID,
                bytes.fromhex("01 00 01 01 00 01 01 01 00 00 09 01 80 00"),
            )

        self.connection.client.on_write = emit_ff82_09
        await self.engine.start_zone(1, 35)

    async def test_zone_zero_ff8a_countdown_is_accepted_with_requested_zone_ff82(self):
        async def emit_zone_zero_countdown(uuid, payload):
            if uuid in (ZONE1_CONFIG_UUID, ZONE2_CONFIG_UUID):
                hours, minutes, seconds = payload[11:14]
                self.requested_runtime = hours * 3600 + minutes * 60 + seconds
                return
            if uuid != COMMAND_UUID or payload != START_ARM_PACKET:
                return

            # This matches the observed device report: byte 1 is zero,
            # while bytes 11/12 contain a valid countdown near the request.
            remaining = max(1, self.requested_runtime - 1)
            minutes, seconds = divmod(remaining, 60)
            countdown = bytearray(16)
            countdown[0] = 0x08
            countdown[1] = 0x00
            countdown[11] = minutes
            countdown[12] = seconds
            await self.engine.notification(COUNTDOWN_UUID, bytes(countdown))
            # FF82 must independently confirm the requested zone is active.
            await self.engine.notification(
                NOTIFY_UUID,
                bytes.fromhex("01 00 01 01 00 01 01 01 00 00 09 01 80 00"),
            )

        self.connection.client.on_write = emit_zone_zero_countdown
        await self.engine.start_zone(1, 600)

    async def test_zone_zero_ff8a_is_not_enough_without_requested_zone_ff82(self):
        async def emit_zone_zero_without_active_ff82(uuid, payload):
            if uuid in (ZONE1_CONFIG_UUID, ZONE2_CONFIG_UUID):
                hours, minutes, seconds = payload[11:14]
                self.requested_runtime = hours * 3600 + minutes * 60 + seconds
                return
            if uuid != COMMAND_UUID or payload != START_ARM_PACKET:
                return

            remaining = max(1, self.requested_runtime - 1)
            minutes, seconds = divmod(remaining, 60)
            countdown = bytearray(16)
            countdown[0] = 0x08
            countdown[1] = 0x00
            countdown[11] = minutes
            countdown[12] = seconds
            await self.engine.notification(COUNTDOWN_UUID, bytes(countdown))
            # Fresh FF82 says both zones are stopped; do not accept FF8A alone.
            await self.engine.notification(
                NOTIFY_UUID,
                bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00"),
            )

        self.connection.client.on_write = emit_zone_zero_without_active_ff82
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

    async def test_zone1_stop_preserves_zone2_and_accepts_zone2_still_running(self):
        self.connection.client.read_values = {
            NOTIFY_UUID: bytes.fromhex(
                "01 00 02 01 01 00 02 03 01 00 05 09 00 00"
            ),
            COMMAND_UUID: bytes.fromhex(
                "01 00 02 01 01 02 01 01 00 00 00 00"
            ),
        }

        async def emit_zone_stop(uuid, payload):
            if uuid == COMMAND_UUID and payload != STOP_PACKET:
                await self.engine.notification(
                    NOTIFY_UUID,
                    bytes.fromhex(
                        "01 00 02 01 00 00 02 03 01 00 01 09 00 00"
                    ),
                )

        self.connection.client.on_write = emit_zone_stop
        status = await self.engine.stop_zone(1)

        self.assertEqual(
            self.connection.client.reads,
            [NOTIFY_UUID, COMMAND_UUID],
        )
        self.assertEqual(
            self.connection.client.writes,
            [
                (
                    COMMAND_UUID,
                    bytes.fromhex(
                        "01 00 02 01 00 02 03 01 00 00 00 00"
                    ),
                    True,
                )
            ],
        )
        self.assertEqual(status.zone1_state, 0x01)
        self.assertEqual(status.zone2_state, 0x09)

    async def test_zone2_stop_preserves_zone1_still_running(self):
        self.connection.client.read_values = {
            NOTIFY_UUID: bytes.fromhex(
                "01 00 02 03 01 00 02 01 01 00 09 05 00 00"
            ),
            COMMAND_UUID: bytes.fromhex(
                "01 00 02 03 01 02 01 01 00 00 00 00"
            ),
        }

        async def emit_zone_stop(uuid, payload):
            if uuid == COMMAND_UUID and payload != STOP_PACKET:
                await self.engine.notification(
                    NOTIFY_UUID,
                    bytes.fromhex(
                        "01 00 02 03 01 00 02 01 00 00 09 01 00 00"
                    ),
                )

        self.connection.client.on_write = emit_zone_stop
        status = await self.engine.stop_zone(2)

        self.assertEqual(
            self.connection.client.writes[0],
            (
                COMMAND_UUID,
                bytes.fromhex("01 00 02 03 01 02 01 00 00 00 00 00"),
                True,
            ),
        )
        self.assertEqual(status.zone1_state, 0x09)
        self.assertEqual(status.zone2_state, 0x01)

    async def test_stop_is_one_ff83_write(self):
        await self.engine.stop()
        self.assertEqual(
            self.connection.client.writes,
            [
                (
                    COMMAND_UUID,
                    bytes.fromhex("01 00 02 01 00 02 01 00 00 00 00 00"),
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
        self.assertIn("command=STOP", output)
        self.assertIn("payload=01 00 02 01 00 02 01 00 00 00 00 00", output)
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

    async def test_other_bleak_errors_keep_retry_behavior(self):
        self.connection.client.write_error = BleakError("temporary transport failure")

        with self.assertRaises(TransactionError):
            await self.engine.start_zone(1, 10)

        self.assertEqual(len(self.connection.client.writes), 3)
        self.assertEqual(self.connection.reconnect_calls, 2)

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
