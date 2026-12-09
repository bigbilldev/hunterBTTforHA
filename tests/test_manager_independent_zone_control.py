"""Manager-level regression tests for independent valve operations."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from hunter_btt.bluetooth.manager import HunterBLEManager, HunterManagerError
from hunter_btt.bluetooth.transaction import TransactionError, TransactionWriteNotPermitted
from hunter_btt.protocol.second_generation import FF82_ZONE_CLOSED_STATES
from hunter_btt.countdown import ZoneCountdown
from hunter_btt.models import HunterState


class FakeTransaction:
    def __init__(self):
        self.start_calls = []
        self.stop_calls = []
        self.stop_errors = []

    async def start_zone(self, zone, runtime, *, other_zone_running=None):
        self.start_calls.append((zone, runtime, other_zone_running))

    async def stop_zone(self, zone, *, other_zone_running=None):
        self.stop_calls.append((zone, other_zone_running))
        if self.stop_errors:
            error = self.stop_errors.pop(0)
            if error is not None:
                raise error

    async def stop(self):
        self.stop_calls.append(("all", None))
        if self.stop_errors:
            error = self.stop_errors.pop(0)
            if error is not None:
                raise error


class ManagerIndependentZoneTests(unittest.IsolatedAsyncioTestCase):
    def _manager(self, zone_count=2):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager._capabilities = SimpleNamespace(zone_count=zone_count)
        manager._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
        manager.transaction = FakeTransaction()
        manager.state = HunterState()
        manager._listeners = set()
        manager._state_callback = None
        manager.command_readiness_issue = lambda: None
        manager.reconnect = AsyncMock()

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


    async def test_single_zone_controller_supports_zone_one_and_rejects_zone_two(self):
        manager = self._manager(zone_count=1)
        await manager.start_zone(1, 30)
        await manager.stop_zone(1)

        self.assertEqual(manager.transaction.start_calls, [(1, 30, False)])
        self.assertEqual(manager.transaction.stop_calls, [(1, False)])
        with self.assertRaisesRegex(HunterManagerError, "Zone 2 is not supported"):
            await manager.stop_zone(2)

    async def test_stop_recovers_full_session_once_then_retries(self):
        manager = self._manager()
        manager.state["zone1_running"] = True
        manager.transaction.stop_errors = [
            TransactionError("FF82 confirmation timed out"),
            None,
        ]

        await manager.stop_zone(1)

        self.assertEqual(manager.reconnect.await_count, 1)
        self.assertEqual(manager.transaction.stop_calls, [(1, False), (1, False)])
        self.assertFalse(manager.state["zone1_running"])

    async def test_stop_does_not_retry_permanent_att_write_rejection(self):
        manager = self._manager()
        manager.state["zone1_running"] = True
        manager.transaction.stop_errors = [
            TransactionWriteNotPermitted("ATT 0x03 Write Not Permitted")
        ]

        with self.assertRaises(TransactionWriteNotPermitted):
            await manager.stop_zone(1)

        manager.reconnect.assert_not_awaited()
        self.assertTrue(manager.state["zone1_running"])

    async def test_stop_does_not_trust_cached_closed_state_before_first_command(self):
        manager = self._manager(zone_count=1)
        manager.state["zone1_valve_state"] = next(iter(FF82_ZONE_CLOSED_STATES))
        manager.state["zone1_running"] = False

        await manager.stop_zone(1)

        self.assertEqual(manager.transaction.stop_calls, [(1, False)])
        manager.reconnect.assert_not_awaited()

    async def test_recovery_accepts_fresh_ff82_closed_state_without_replaying_stop(self):
        manager = self._manager(zone_count=1)
        manager.state["zone1_running"] = True
        manager.transaction.stop_errors = [
            TransactionError("FF82 confirmation timed out")
        ]

        async def recover():
            manager.state["zone1_valve_state"] = next(iter(FF82_ZONE_CLOSED_STATES))
            manager.state["zone1_running"] = False

        manager.reconnect = AsyncMock(side_effect=recover)
        await manager.stop_zone(1)

        self.assertEqual(manager.transaction.stop_calls, [(1, False)])
        manager.reconnect.assert_awaited_once()

    async def test_permanent_att_rejection_on_recovery_retry_is_not_reclassified(self):
        manager = self._manager()
        manager.state["zone1_running"] = True
        manager.transaction.stop_errors = [
            TransactionError("FF82 confirmation timed out"),
            TransactionWriteNotPermitted("ATT 0x03 Write Not Permitted"),
        ]

        with self.assertRaises(TransactionWriteNotPermitted):
            await manager.stop_zone(1)

        manager.reconnect.assert_awaited_once()
        self.assertTrue(manager.state["zone1_running"])


    async def test_stop_recomputes_peer_running_state_after_recovery(self):
        manager = self._manager()
        manager.state["zone1_running"] = True
        calls = 0

        async def stop_zone(zone, *, other_zone_running=None):
            nonlocal calls
            calls += 1
            manager.transaction.stop_calls.append((zone, other_zone_running))
            if calls == 1:
                raise TransactionError("FF82 confirmation timed out")
            self.assertTrue(manager.state["zone2_running"])

        manager.transaction.stop_zone = stop_zone

        async def recover():
            manager.state["zone2_running"] = True
            manager._zone_countdowns[2].start(90)

        manager.reconnect = AsyncMock(side_effect=recover)
        await manager.stop_zone(1)

        self.assertEqual(manager.transaction.stop_calls, [(1, False), (1, True)])
        manager.reconnect.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
