"""Tests for refreshing live Hunter controller values."""

import unittest
from unittest.mock import AsyncMock, patch

from hunter_btt.bluetooth.manager import HunterBLEManager
from hunter_btt.countdown import ZoneCountdown
from hunter_btt.const import BATTERY_REFRESH_INTERVAL
from hunter_btt.models import HunterState
from hunter_btt.protocol.uuids import BATTERY_LEVEL_UUID, COUNTDOWN_UUID, NOTIFY_UUID
from hunter_btt.bluetooth.transaction import HunterTransactionEngine


class FakeClock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeBatteryConnection:
    def __init__(self):
        self.read_count = 0

    async def read(self, uuid):
        if uuid != BATTERY_LEVEL_UUID:
            raise AssertionError(f"Unexpected characteristic read: {uuid}")
        self.read_count += 1
        return bytes((76,))


class ManagerRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_reads_and_updates_battery_level(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.connection = FakeBatteryConnection()
        manager.state = HunterState()
        manager._listeners = set()
        manager._state_callback = None
        manager.ensure_connected = AsyncMock()

        state = await manager.refresh()

        self.assertEqual(state["battery"], 76)
        self.assertEqual(manager.state.battery, 76)
        self.assertEqual(manager.ensure_connected.await_count, 1)

    async def test_refresh_throttles_battery_reads_for_six_hours(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.connection = FakeBatteryConnection()
        manager.state = HunterState({"battery": 64})
        manager._listeners = set()
        manager._state_callback = None
        manager.ensure_connected = AsyncMock()
        manager._last_battery_refresh = 100.0

        # A five-minute coordinator update must not trigger another 2A19 read.
        with patch("hunter_btt.bluetooth.manager.time.monotonic", return_value=200.0):
            state = await manager.refresh()

        self.assertEqual(state["battery"], 64)
        self.assertEqual(manager.connection.read_count, 0)

        # The first coordinator update after six hours performs one read.
        due_time = 100.0 + BATTERY_REFRESH_INTERVAL.total_seconds() + 1
        with patch("hunter_btt.bluetooth.manager.time.monotonic", return_value=due_time):
            state = await manager.refresh()

        self.assertEqual(state["battery"], 76)
        self.assertEqual(manager.connection.read_count, 1)

    async def test_ff8a_updates_remaining_time_and_ignores_completion_reset(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.transaction = HunterTransactionEngine(None)
        manager.state = HunterState({
            "running": True,
            "active_zone": 1,
            "remaining_seconds": 20,
            "zone1_valve_state": 0x05,
        })
        monotonic = FakeClock(100.0)
        wall = FakeClock(1_700_000_000.0)
        manager._zone_countdowns[1] = ZoneCountdown(
            clock=monotonic,
            wall_clock=wall,
        )
        manager._zone_countdowns[1].start(20)
        manager.state["zone_deadlines"] = {
            1: int(manager._zone_countdowns[1].deadline_timestamp),
            2: None,
        }
        monotonic.advance(1)
        wall.advance(1)
        manager._listeners = set()
        manager._state_callback = None
        notified = []
        manager.add_listener(lambda state: notified.append(state["remaining_seconds"]))

        await manager._handle_notification(
            COUNTDOWN_UUID,
            bytes.fromhex("08 00 00 00 00 00 00 00 00 00 00 00 13 00 00 00"),
        )
        self.assertEqual(manager.state["remaining_seconds"], 19)

        # The controller returns to the programmed duration at completion.
        # Do not interpret that reset as an increase in remaining time.
        await manager._handle_notification(
            COUNTDOWN_UUID,
            bytes.fromhex("08 00 00 00 00 00 00 00 00 00 00 00 14 00 00 00"),
        )
        self.assertEqual(manager.state["remaining_seconds"], 19)
        self.assertEqual(notified, [])

        await manager._handle_notification(
            NOTIFY_UUID,
            bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00"),
        )
        self.assertFalse(manager.state["running"])
        self.assertEqual(manager.state["remaining_seconds"], 0)
        self.assertEqual(manager.state["zone_deadlines"], {1: None, 2: None})
        self.assertEqual(notified[-1], 0)


    async def test_ff8a_material_deadline_correction_is_published(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        monotonic = FakeClock(100.0)
        wall = FakeClock(1_700_000_000.0)
        manager._zone_countdowns = {
            1: ZoneCountdown(clock=monotonic, wall_clock=wall),
            2: ZoneCountdown(clock=monotonic, wall_clock=wall),
        }
        manager.transaction = HunterTransactionEngine(None)
        manager.state = HunterState({
            "running": True,
            "active_zone": 1,
            "remaining_seconds": 20,
            "zone1_valve_state": 0x05,
            "zone_deadlines": {1: 1_700_000_020, 2: None},
        })
        manager._zone_countdowns[1].start(20)
        manager._listeners = set()
        manager._state_callback = None
        published = []
        manager.add_listener(
            lambda state: published.append(state["zone_deadlines"][1])
        )

        # Five seconds later, the controller's 12-second report moves the
        # deadline three seconds earlier: this is a meaningful correction.
        monotonic.advance(5)
        wall.advance(5)
        payload = bytes.fromhex(
            "08 00 00 00 00 00 00 00 00 00 00 00 0C 00 00 00"
        )
        await manager._handle_notification(COUNTDOWN_UUID, payload)

        self.assertEqual(manager.state["zone_deadlines"][1], 1_700_000_017)
        self.assertEqual(published, [1_700_000_017])

    async def test_ff82_updates_per_zone_controller_valve_state(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.transaction = HunterTransactionEngine(None)
        manager.state = HunterState()
        manager._listeners = set()
        manager._state_callback = None
        notified = []
        manager.add_listener(
            lambda state: notified.append(
                (state.get("zone1_valve_state"), state.get("zone2_valve_state"))
            )
        )

        await manager._handle_notification(
            NOTIFY_UUID,
            bytes.fromhex("01 00 01 01 01 00 01 01 00 00 05 01 80 00"),
        )

        self.assertEqual(manager.state["zone1_valve_state"], 0x05)
        self.assertEqual(manager.state["zone2_valve_state"], 0x01)
        self.assertEqual(notified, [(0x05, 0x01)])

        await manager._handle_notification(
            NOTIFY_UUID,
            bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00"),
        )

        self.assertEqual(manager.state["zone1_valve_state"], 0x01)
        self.assertEqual(manager.state["zone2_valve_state"], 0x01)
        self.assertEqual(notified[-1], (0x01, 0x01))

    async def test_ff82_09_is_reported_as_open_and_running(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.transaction = HunterTransactionEngine(None)
        manager.state = HunterState()
        manager._listeners = set()
        manager._state_callback = None
        notified = []
        manager.add_listener(
            lambda state: notified.append(
                (state.get("running"), state.get("active_zone"))
            )
        )

        # Field log: Zone 1 FF82 state 0x09, followed by an FF8A
        # 29:59 countdown, while the valve was open.
        await manager._handle_notification(
            NOTIFY_UUID,
            bytes.fromhex("01 00 01 01 00 01 01 01 00 00 09 01 80 00"),
        )

        self.assertEqual(manager.state["zone1_valve_state"], 0x09)
        self.assertEqual(manager.state["zone2_valve_state"], 0x01)
        self.assertTrue(manager.state["running"])
        self.assertEqual(manager.state["active_zone"], 1)
        self.assertEqual(notified, [(True, 1)])

    async def test_ff82_11_is_manual_running_state(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.transaction = HunterTransactionEngine(None)
        manager.state = HunterState()
        manager._listeners = set()
        manager._state_callback = None

        await manager._handle_notification(
            NOTIFY_UUID,
            bytes.fromhex("01 00 01 01 00 00 01 01 00 00 11 01 80 00"),
        )

        self.assertTrue(manager.state["zone1_running"])
        self.assertFalse(manager.state["zone2_running"])
        self.assertTrue(manager.state["running"])
        self.assertEqual(manager.state["zone1_valve_state"], 0x11)

    async def test_ff82_running_notification_sets_active_zone(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.transaction = HunterTransactionEngine(None)
        manager.state = HunterState()
        manager._listeners = set()
        manager._state_callback = None

        await manager._handle_notification(
            NOTIFY_UUID,
            bytes.fromhex("01 00 01 01 01 00 01 01 00 00 05 01 80 00"),
        )

        self.assertTrue(manager.state["running"])
        self.assertEqual(manager.state["active_zone"], 1)

    async def test_battery_notification_updates_state_and_listeners(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.transaction = HunterTransactionEngine(None)
        manager.state = HunterState({"battery": 64})
        manager._listeners = set()
        manager._state_callback = None
        notified = []
        manager.add_listener(lambda state: notified.append(state["battery"]))

        await manager._handle_notification(BATTERY_LEVEL_UUID, bytes((82,)))

        self.assertEqual(manager.state.battery, 82)
        self.assertEqual(notified, [82])
        self.assertEqual(
            await manager.transaction.wait_for_notification(BATTERY_LEVEL_UUID),
            bytes((82,)),
        )

    async def test_invalid_battery_notification_does_not_overwrite_last_value(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.transaction = HunterTransactionEngine(None)
        manager.state = HunterState({"battery": 64})
        manager._listeners = set()
        manager._state_callback = None

        with self.assertLogs("hunter_btt.bluetooth.manager", level="WARNING"):
            await manager._handle_notification(BATTERY_LEVEL_UUID, bytes((101,)))

        self.assertEqual(manager.state.battery, 64)

    async def test_battery_read_rejects_malformed_payload_and_retains_last_value(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.connection = FakeBatteryConnection()
        manager.connection.read = AsyncMock(return_value=bytes((76, 0)))
        manager.state = HunterState({"battery": 64})
        manager._listeners = set()
        manager._state_callback = None
        manager.ensure_connected = AsyncMock()

        with self.assertLogs("hunter_btt.bluetooth.manager", level="WARNING"):
            battery = await manager.refresh_battery()

        self.assertEqual(battery, 64)
        self.assertEqual(manager.state.battery, 64)

    async def test_battery_read_failure_is_non_fatal_and_retains_last_value(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.connection = FakeBatteryConnection()
        manager.connection.read = AsyncMock(side_effect=RuntimeError("GATT Error 133"))
        manager.state = HunterState({"battery": 64})
        manager._listeners = set()
        manager._state_callback = None
        manager.ensure_connected = AsyncMock()

        with self.assertLogs("hunter_btt.bluetooth.manager", level="WARNING"):
            battery = await manager.refresh_battery()

        self.assertEqual(battery, 64)
        self.assertEqual(manager.state.battery, 64)
        self.assertEqual(manager.ensure_connected.await_count, 1)


if __name__ == "__main__":
    unittest.main()
