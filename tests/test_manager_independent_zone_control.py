"""Manager-level regression tests for independent valve operations."""

import unittest
from types import SimpleNamespace

from hunter_btt.bluetooth.manager import HunterBLEManager
from hunter_btt.countdown import ZoneCountdown
from hunter_btt.models import HunterState


class FakeTransaction:
    def __init__(self):
        self.start_calls = []
        self.stop_calls = []

    async def start_zone(self, zone, runtime, *, other_zone_running=None):
        self.start_calls.append((zone, runtime, other_zone_running))

    async def stop_zone(self, zone, *, other_zone_running=None):
        self.stop_calls.append((zone, other_zone_running))


class ManagerIndependentZoneTests(unittest.IsolatedAsyncioTestCase):
    def _manager(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._capabilities = SimpleNamespace(zone_count=2)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.transaction = FakeTransaction()
        manager.state = HunterState()
        manager._listeners = set()
        manager._state_callback = None
        manager.command_readiness_issue = lambda: None

        async def ensure_connected():
            return None

        manager.ensure_connected = ensure_connected
        return manager

    async def test_start_zone_two_passes_running_zone_one_to_ff83_builder(self):
        manager = self._manager()
        manager.state["zone1_running"] = True
        manager._zone_countdowns[1].start(120)

        await manager.start_zone(2, 60)

        self.assertEqual(manager.transaction.start_calls, [(2, 60, True)])
        self.assertTrue(manager.state["zone1_running"])
        self.assertTrue(manager.state["zone2_running"])
        self.assertEqual(manager.state["zone_countdowns"], {1: 120, 2: 60})

    async def test_stop_zone_one_keeps_zone_two_running_and_counting(self):
        manager = self._manager()
        manager.state["zone1_running"] = True
        manager.state["zone2_running"] = True
        manager._zone_countdowns[1].start(60)
        manager._zone_countdowns[2].start(30)

        await manager.stop_zone(1)

        self.assertEqual(manager.transaction.stop_calls, [(1, True)])
        self.assertFalse(manager.state["zone1_running"])
        self.assertTrue(manager.state["zone2_running"])
        self.assertTrue(manager.state["running"])
        self.assertEqual(manager.state["active_zone"], 2)
        self.assertEqual(manager.state["remaining_seconds"], 30)
        self.assertEqual(manager.state["zone_countdowns"], {1: 0, 2: 30})

    async def test_stop_zone_two_keeps_zone_one_running_and_counting(self):
        manager = self._manager()
        manager.state["zone1_running"] = True
        manager.state["zone2_running"] = True
        manager._zone_countdowns[1].start(45)
        manager._zone_countdowns[2].start(20)

        await manager.stop_zone(2)

        self.assertEqual(manager.transaction.stop_calls, [(2, True)])
        self.assertTrue(manager.state["zone1_running"])
        self.assertFalse(manager.state["zone2_running"])
        self.assertTrue(manager.state["running"])
        self.assertEqual(manager.state["active_zone"], 1)
        self.assertEqual(manager.state["remaining_seconds"], 45)
        self.assertEqual(manager.state["zone_countdowns"], {1: 45, 2: 0})


if __name__ == "__main__":
    unittest.main()
