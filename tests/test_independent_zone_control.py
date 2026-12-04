"""Regression tests for native independent per-zone FF83 operations."""

import unittest

from hunter_btt.bluetooth.transaction import (
    HunterTransactionEngine,
    build_global_stop_packet,
    build_zone_command_packet,
)
from hunter_btt.protocol.generation import HunterGeneration
from hunter_btt.protocol.second_generation import parse_ff83
from hunter_btt.protocol.uuids import COMMAND_UUID, NOTIFY_UUID, ZONE_COUNTDOWN_UUIDS


INITIAL = parse_ff83(bytes.fromhex("01 00 01 01 00 01 01 00 00 00 00 00"))
BOTH_RUNNING = parse_ff83(bytes.fromhex("01 00 01 01 01 01 01 01 00 00 00 00"))
BOTH_RUNNING_STATUS = bytes.fromhex("01 00 01 01 01 00 01 01 01 00 05 05 80 00")
ZONE1_STOPPED_ZONE2_RUNNING = bytes.fromhex("01 00 01 01 00 00 01 01 01 00 01 05 80 00")
BOTH_STOPPED = bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00")


class FakeClient:
    def __init__(self):
        self.writes = []
        self.on_write = None

    async def write(self, uuid, payload, response=None):
        self.writes.append((uuid, bytes(payload), response))
        if self.on_write:
            await self.on_write(uuid, bytes(payload))


class FakeConnection:
    def __init__(self):
        self.client = FakeClient()

    async def ensure_connection(self):
        return None

    async def reconnect(self):
        return None


class FF83BuilderTests(unittest.TestCase):
    def test_start_zone_two_preserves_running_zone_one(self):
        packet = build_zone_command_packet(
            parse_ff83(bytes.fromhex("01 00 01 01 01 01 01 00 00 00 00 00")),
            2,
            running=True,
            other_zone_running=True,
        )
        self.assertEqual(packet[4], 1)
        self.assertEqual(packet[7], 1)
        self.assertEqual(packet[11], 0)

    def test_individual_zone_two_stop_preserves_zone_one(self):
        packet = build_zone_command_packet(
            BOTH_RUNNING,
            2,
            running=False,
            other_zone_running=True,
        )
        self.assertEqual(packet[4], 1)
        self.assertEqual(packet[7], 0)

    def test_individual_zone_one_stop_preserves_zone_two(self):
        packet = build_zone_command_packet(
            BOTH_RUNNING,
            1,
            running=False,
            other_zone_running=True,
        )
        self.assertEqual(packet[4], 0)
        self.assertEqual(packet[7], 1)
        self.assertEqual(packet[11], 0)

    def test_global_stop_clears_both_manual_flags_and_special_setting(self):
        packet = build_global_stop_packet(BOTH_RUNNING)
        self.assertEqual(packet[4], 0)
        self.assertEqual(packet[7], 0)
        self.assertEqual(packet[11], 0)


class IndependentZoneTransactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connection = FakeConnection()
        self.engine = HunterTransactionEngine(self.connection)
        self.engine.set_generation(HunterGeneration.SECOND)
        self.engine.set_ff83_config(INITIAL)

    async def test_start_zone_two_does_not_clear_zone_one(self):
        self.engine.set_ff83_config(
            parse_ff83(bytes.fromhex("01 00 01 01 01 01 01 00 00 00 00 00"))
        )

        async def notify(uuid, payload):
            if uuid == COMMAND_UUID and payload[4] == 1 and payload[7] == 1:
                countdown = bytearray(16)
                countdown[0] = 8
                countdown[12] = 9
                await self.engine.notification(ZONE_COUNTDOWN_UUIDS[2], bytes(countdown))
                await self.engine.notification(NOTIFY_UUID, BOTH_RUNNING_STATUS)

        self.connection.client.on_write = notify
        await self.engine.start_zone(2, 10, other_zone_running=True)
        arm = self.connection.client.writes[-1][1]
        self.assertEqual(arm[4], 1)
        self.assertEqual(arm[7], 1)
        self.assertTrue(self.engine._ff83_config.zone1_enable_manual)
        self.assertTrue(self.engine._ff83_config.zone2_enable_manual)

    async def test_start_zone_one_does_not_clear_zone_two(self):
        self.engine.set_ff83_config(
            parse_ff83(bytes.fromhex("01 00 01 01 00 01 01 01 00 00 00 00"))
        )

        async def notify(uuid, payload):
            if uuid == COMMAND_UUID and payload[4] == 1 and payload[7] == 1:
                countdown = bytearray(16)
                countdown[0] = 8
                countdown[12] = 9
                await self.engine.notification(ZONE_COUNTDOWN_UUIDS[1], bytes(countdown))
                await self.engine.notification(NOTIFY_UUID, BOTH_RUNNING_STATUS)

        self.connection.client.on_write = notify
        await self.engine.start_zone(1, 10, other_zone_running=True)
        command = self.connection.client.writes[-1][1]
        self.assertEqual(command[4], 1)
        self.assertEqual(command[7], 1)

    async def test_stop_zone_one_leaves_zone_two_running(self):
        self.engine.set_ff83_config(BOTH_RUNNING)

        async def notify(uuid, payload):
            if uuid == COMMAND_UUID and payload[4] == 0 and payload[7] == 1:
                await self.engine.notification(NOTIFY_UUID, ZONE1_STOPPED_ZONE2_RUNNING)

        self.connection.client.on_write = notify
        await self.engine.stop_zone(1, other_zone_running=True)
        command = self.connection.client.writes[-1][1]
        self.assertEqual(command[4], 0)
        self.assertEqual(command[7], 1)

    async def test_stop_zone_two_leaves_zone_one_running(self):
        self.engine.set_ff83_config(BOTH_RUNNING)

        async def notify(uuid, payload):
            if uuid == COMMAND_UUID and payload[4] == 1 and payload[7] == 0:
                await self.engine.notification(
                    NOTIFY_UUID,
                    bytes.fromhex("01 00 01 01 01 00 01 01 00 00 05 01 80 00"),
                )

        self.connection.client.on_write = notify
        await self.engine.stop_zone(2, other_zone_running=True)
        command = self.connection.client.writes[-1][1]
        self.assertEqual(command[4], 1)
        self.assertEqual(command[7], 0)

    async def test_global_stop_clears_both_zones(self):
        self.engine.set_ff83_config(BOTH_RUNNING)

        async def notify(uuid, payload):
            if uuid == COMMAND_UUID and payload[4] == 0 and payload[7] == 0:
                await self.engine.notification(NOTIFY_UUID, BOTH_STOPPED)

        self.connection.client.on_write = notify
        await self.engine.stop()
        command = self.connection.client.writes[-1][1]
        self.assertEqual(command[4], 0)
        self.assertEqual(command[7], 0)
        self.assertEqual(command[11], 0)


if __name__ == "__main__":
    unittest.main()
