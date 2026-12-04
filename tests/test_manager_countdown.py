"""Manager-level FF82/FF8A countdown integration tests."""

import unittest

from hunter_btt.bluetooth.manager import HunterBLEManager
from hunter_btt.countdown import ZoneCountdown
from hunter_btt.models import HunterState
from hunter_btt.protocol.uuids import COUNTDOWN_UUID, ZONE2_COUNTDOWN_UUID, NOTIFY_UUID


FF82_ZONE1_RUNNING = bytes.fromhex("01 00 01 01 01 00 01 01 00 00 05 01 80 00")
FF82_ALL_STOPPED = bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00")
FF8A_ZONE1_405_SECONDS = bytes.fromhex("08 00 00 00 00 00 00 00 00 00 00 06 2D 00 00 00")
FF8F_ZONE2_300_SECONDS = bytes.fromhex("08 00 00 00 00 00 00 00 00 00 00 05 00 00 00 00")


class FakeTransaction:
    async def notification(self, uuid, payload):
        return None


class FakeClock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class ManagerCountdownTests(unittest.IsolatedAsyncioTestCase):
    def _manager(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager.state = HunterState()
        manager.transaction = FakeTransaction()
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager._listeners = set()
        manager._state_callback = None
        return manager

    async def test_ff8a_updates_zone_one_only_when_confirmed_active_by_ff82(self):
        manager = self._manager()
        await manager._handle_notification(NOTIFY_UUID, FF82_ZONE1_RUNNING)
        await manager._handle_notification(COUNTDOWN_UUID, FF8A_ZONE1_405_SECONDS)
        self.assertEqual(manager.state["zone_countdowns"], {1: 405, 2: 0})
        self.assertEqual(manager.state["remaining_seconds"], 405)

    async def test_both_countdown_channels_update_when_both_zones_are_running(self):
        manager = self._manager()
        both_running = bytes.fromhex(
            "01 00 01 01 01 00 01 01 01 00 05 05 80 00"
        )
        await manager._handle_notification(NOTIFY_UUID, both_running)
        await manager._handle_notification(COUNTDOWN_UUID, FF8A_ZONE1_405_SECONDS)
        await manager._handle_notification(ZONE2_COUNTDOWN_UUID, FF8F_ZONE2_300_SECONDS)

        self.assertTrue(manager.state["zone1_running"])
        self.assertTrue(manager.state["zone2_running"])
        self.assertEqual(manager.state["zone_countdowns"], {1: 405, 2: 300})
        self.assertTrue(manager.state["running"])

    async def test_ff8f_for_zone_two_is_ignored_when_zone_one_is_active(self):
        manager = self._manager()
        await manager._handle_notification(NOTIFY_UUID, FF82_ZONE1_RUNNING)
        await manager._handle_notification(ZONE2_COUNTDOWN_UUID, FF8F_ZONE2_300_SECONDS)
        self.assertEqual(manager.state["zone_countdowns"], {1: 0, 2: 0})

    async def test_ff82_stop_clears_zone_countdowns(self):
        manager = self._manager()
        await manager._handle_notification(NOTIFY_UUID, FF82_ZONE1_RUNNING)
        await manager._handle_notification(COUNTDOWN_UUID, FF8A_ZONE1_405_SECONDS)
        await manager._handle_notification(NOTIFY_UUID, FF82_ALL_STOPPED)
        self.assertEqual(manager.state["zone_countdowns"], {1: 0, 2: 0})
        self.assertFalse(manager.state["running"])

    async def test_stop_clears_deadlines_and_publishes_without_type_error(self):
        manager = self._manager()
        monotonic = FakeClock(100.0)
        wall = FakeClock(1_700_000_000.0)
        manager._zone_countdowns = {
            1: ZoneCountdown(clock=monotonic, wall_clock=wall),
            2: ZoneCountdown(clock=monotonic, wall_clock=wall),
        }
        manager._zone_countdowns[1].start(600)
        manager.state["running"] = True
        manager.state["active_zone"] = 1
        manager.state["zone_deadlines"] = {
            1: 1_700_000_600,
            2: None,
        }
        manager.connected = True
        manager.ensure_connected = self._async_noop
        manager.command_readiness_issue = lambda: None
        manager.transaction = type(
            "StopTransaction",
            (),
            {"stop": self._async_noop},
        )()
        calls = []
        manager._listeners = {lambda state: calls.append(dict(state))}

        await manager.stop()

        self.assertFalse(manager.state["running"])
        self.assertEqual(manager.state["active_zone"], 0)
        self.assertEqual(manager.state["remaining_seconds"], 0)
        self.assertEqual(manager.state["zone_deadlines"], {1: None, 2: None})
        self.assertEqual(len(calls), 1)

    @staticmethod
    async def _async_noop(*args, **kwargs):
        return None

    async def test_ff8a_initial_sync_publishes_deadline_but_ticks_stay_internal(self):
        manager = self._manager()
        monotonic = FakeClock(100.0)
        wall = FakeClock(1_700_000_000.0)
        manager._zone_countdowns = {
            1: ZoneCountdown(clock=monotonic, wall_clock=wall),
            2: ZoneCountdown(clock=monotonic, wall_clock=wall),
        }
        calls = []
        manager._listeners = {lambda state: calls.append(dict(state))}
        await manager._handle_notification(NOTIFY_UUID, FF82_ZONE1_RUNNING)
        calls.clear()

        # First FF8A synchronization establishes the published deadline.
        await manager._handle_notification(COUNTDOWN_UUID, FF8A_ZONE1_405_SECONDS)
        self.assertEqual(len(calls), 1)
        first_deadline = manager.state["zone_deadlines"][1]
        self.assertEqual(first_deadline, 1_700_000_405)

        # A normal one-second FF8A tick leaves the deadline unchanged and
        # must not publish another Home Assistant state update.
        calls.clear()
        monotonic.advance(1)
        wall.advance(1)
        await manager._handle_notification(
            COUNTDOWN_UUID,
            bytes.fromhex("08 00 00 00 00 00 00 00 00 00 00 06 2C 00 00 00"),
        )
        self.assertEqual(manager.state["remaining_seconds"], 404)
        self.assertEqual(manager.state["zone_deadlines"][1], first_deadline)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
