"""Manager-level FF82/FF8A countdown integration tests."""

import unittest

from hunter_btt.bluetooth.manager import HunterBLEManager
from hunter_btt.countdown import ZoneCountdown
from hunter_btt.models import HunterState
from hunter_btt.protocol.uuids import COUNTDOWN_UUID, NOTIFY_UUID


FF82_ZONE1_RUNNING = bytes.fromhex("01 00 01 01 01 00 01 01 00 00 05 01 80 00")
FF82_ALL_STOPPED = bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00")
FF8A_ZONE1_405_SECONDS = bytes.fromhex("08 01 00 00 00 00 00 00 00 00 00 06 2D 00 00 00")
FF8A_ZONE2_300_SECONDS = bytes.fromhex("08 02 00 00 00 00 00 00 00 00 00 05 00 00 00 00")


class FakeTransaction:
    async def notification(self, uuid, payload):
        return None


class ManagerCountdownTests(unittest.IsolatedAsyncioTestCase):
    def _manager(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager.state = HunterState()
        manager.transaction = FakeTransaction()
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager._listeners = set()
        manager._state_callback = None
        return manager

    async def test_ff8a_updates_only_zone_confirmed_active_by_ff82(self):
        manager = self._manager()
        await manager._handle_notification(NOTIFY_UUID, FF82_ZONE1_RUNNING)
        await manager._handle_notification(COUNTDOWN_UUID, FF8A_ZONE1_405_SECONDS)
        self.assertEqual(manager.state["zone_countdowns"], {1: 405, 2: 0})
        self.assertEqual(manager.state["remaining_seconds"], 405)

    async def test_ff8a_for_other_zone_is_ignored_when_not_active(self):
        manager = self._manager()
        await manager._handle_notification(NOTIFY_UUID, FF82_ZONE1_RUNNING)
        await manager._handle_notification(COUNTDOWN_UUID, FF8A_ZONE2_300_SECONDS)
        self.assertEqual(manager.state["zone_countdowns"], {1: 0, 2: 0})

    async def test_ff82_stop_clears_zone_countdowns(self):
        manager = self._manager()
        await manager._handle_notification(NOTIFY_UUID, FF82_ZONE1_RUNNING)
        await manager._handle_notification(COUNTDOWN_UUID, FF8A_ZONE1_405_SECONDS)
        await manager._handle_notification(NOTIFY_UUID, FF82_ALL_STOPPED)
        self.assertEqual(manager.state["zone_countdowns"], {1: 0, 2: 0})
        self.assertFalse(manager.state["running"])

    async def test_ff8a_tick_updates_internal_state_without_listener_publication(self):
        manager = self._manager()
        calls = []
        manager._listeners = {lambda state: calls.append(dict(state))}
        await manager._handle_notification(NOTIFY_UUID, FF82_ZONE1_RUNNING)
        calls.clear()
        await manager._handle_notification(COUNTDOWN_UUID, FF8A_ZONE1_405_SECONDS)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
