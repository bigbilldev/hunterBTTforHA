"""Tests for the explicit FFA5 GATT cache diagnostic."""

import logging
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from hunter_btt.bluetooth.client import (
    HunterBLEClient,
    _GattCacheSourceHandler,
)
from hunter_btt.bluetooth.manager import HunterBLEManager, HunterManagerError
from hunter_btt.models import HunterState
from hunter_btt.protocol.generation import HunterGeneration
from hunter_btt.protocol.uuids import NOTIFY_UUID


FF82_STOPPED = bytes.fromhex("01 00 01 01 00 00 01 01 00 00 01 01 80 00")
FF82_ZONE1_RUNNING = bytes.fromhex("01 00 01 01 01 00 01 01 00 00 05 01 80 00")


class FakeBackend:
    def __init__(self, feature_flags):
        self._feature_flags = feature_flags


class FakeBleakClient:
    def __init__(self, feature_flags):
        self._backend = FakeBackend(feature_flags)
        self.is_connected = True
        self.clear_cache = AsyncMock(return_value=True)


class FFA5CacheClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_clear_gatt_caches_calls_supported_clear_cache_once(self):
        client = HunterBLEClient(None, "AA:BB:CC:DD:EE:FF")
        # aioesphomeapi is a Home Assistant runtime dependency but is not
        # installed by this repository's lightweight unit-test workflow.
        # Supply only the feature-flag constant needed by this isolated test.
        api_stub = types.ModuleType("aioesphomeapi")
        api_stub.BluetoothProxyFeature = SimpleNamespace(
            CACHE_CLEARING=SimpleNamespace(value=128)
        )
        active = FakeBleakClient(128)
        client._client = active

        with patch.dict(sys.modules, {"aioesphomeapi": api_stub}):
            await client.clear_gatt_caches()

        active.clear_cache.assert_awaited_once_with()

    async def test_clear_gatt_caches_refuses_host_only_clear(self):
        client = HunterBLEClient(None, "AA:BB:CC:DD:EE:FF")
        api_stub = types.ModuleType("aioesphomeapi")
        api_stub.BluetoothProxyFeature = SimpleNamespace(
            CACHE_CLEARING=SimpleNamespace(value=128)
        )
        active = FakeBleakClient(0)
        client._client = active

        with patch.dict(sys.modules, {"aioesphomeapi": api_stub}):
            with self.assertRaisesRegex(Exception, "does not advertise CACHE_CLEARING"):
                await client.clear_gatt_caches()

        active.clear_cache.assert_not_awaited()

    async def test_native_inventory_logs_ffa5_descriptor_and_ffa1_parent(self):
        descriptor_type = type(
            "FakeDescriptor",
            (),
            {"uuid": "0000ffa5-0000-1000-8000-00805f9b34fb", "handle": 0x0064},
        )
        cccd_type = type(
            "FakeDescriptor",
            (),
            {"uuid": "00002902-0000-1000-8000-00805f9b34fb", "handle": 0x0065},
        )
        declaration_type = type(
            "FakeDescriptor",
            (),
            {"uuid": "00002803-0000-1000-8000-00805f9b34fb", "handle": 0x0063},
        )
        parent = type(
            "FakeCharacteristic",
            (),
            {
                "uuid": "0000ffa1-0000-1000-8000-00805f9b34fb",
                "handle": 94,
                "descriptors": [
                    declaration_type(),
                    descriptor_type(),
                    cccd_type(),
                ],
            },
        )()
        service = type(
            "FakeService",
            (),
            {
                "uuid": "0000ff80-0000-1000-8000-00805f9b34fb",
                "characteristics": [parent],
            },
        )()
        backend = SimpleNamespace(
            _feature_flags=255,
            _device_info=SimpleNamespace(esphome_version="2026.11.0"),
        )
        active = SimpleNamespace(services=[service], _backend=backend)
        client = HunterBLEClient(None, "AA:BB:CC:DD:EE:FF")
        client._client = active
        client._last_service_cache_source = "proxy_fresh_gatt_discovery"

        with self.assertLogs("hunter_btt.bluetooth.client", level="WARNING") as logs:
            client._log_backend_ffa5_inventory()

        output = "\n".join(logs.output)
        self.assertIn("service_cache_source=proxy_fresh_gatt_discovery", output)
        self.assertIn("characteristic_count=1", output)
        self.assertIn("FFA5_descriptor_handle_0x0064", output)
        self.assertIn("CCCD_descriptor_handle_0x0065", output)
        self.assertIn("FFA1_parent={'uuid': '0000ffa1", output)

    async def test_cache_source_handler_identifies_hit_and_miss(self):
        handler = _GattCacheSourceHandler("AA:BB:CC:DD:EE:FF")
        hit = logging.LogRecord(
            "bleak_esphome.backend.client",
            logging.DEBUG,
            __file__,
            1,
            "%s: Cached services hit",
            ("ESPHome [proxy]: Hunter - AA:BB:CC:DD:EE:FF",),
            None,
        )
        handler.emit(hit)
        self.assertEqual(handler.source, "host_lru_cache_hit")

        miss = logging.LogRecord(
            "bleak_esphome.backend.client",
            logging.DEBUG,
            __file__,
            2,
            "%s: Cached services miss",
            ("ESPHome [proxy]: Hunter - AA:BB:CC:DD:EE:FF",),
            None,
        )
        handler.emit(miss)
        self.assertEqual(handler.source, "proxy_fresh_gatt_discovery")


class FFA5CacheManagerTests(unittest.IsolatedAsyncioTestCase):
    def _manager(self):
        manager = HunterBLEManager.__new__(HunterBLEManager)
        manager.address = "AA:BB:CC:DD:EE:FF"
        manager.connected = True
        manager.connection = type("Connection", (), {"connected": True})()
        manager._generation = HunterGeneration.SECOND
        manager.state = HunterState()
        manager.state["running"] = False
        manager.state["remaining_seconds"] = 0
        manager.client = type(
            "Client",
            (),
            {"clear_gatt_caches": AsyncMock(), "notification_status": {}, "gatt_inventory": []},
        )()
        manager.transaction = SimpleNamespace(
            read=AsyncMock(return_value=FF82_STOPPED)
        )
        manager.disconnect = AsyncMock()
        manager.connect = AsyncMock()
        return manager

    async def test_diagnostic_clears_then_disconnects_and_reconnects(self):
        manager = self._manager()

        await manager.run_ffa5_cache_diagnostic()

        manager.transaction.read.assert_awaited_once_with(NOTIFY_UUID)
        manager.client.clear_gatt_caches.assert_awaited_once_with()
        manager.disconnect.assert_awaited_once_with()
        manager.connect.assert_awaited_once_with()

    async def test_diagnostic_refuses_when_live_ff82_reports_a_running_zone(self):
        manager = self._manager()
        manager.transaction.read = AsyncMock(return_value=FF82_ZONE1_RUNNING)

        with self.assertRaisesRegex(HunterManagerError, "both zones stopped"):
            await manager.run_ffa5_cache_diagnostic()

        manager.client.clear_gatt_caches.assert_not_awaited()
        manager.disconnect.assert_not_awaited()
        manager.connect.assert_not_awaited()

    async def test_diagnostic_refuses_to_interrupt_watering(self):
        manager = self._manager()
        manager.state["running"] = True

        with self.assertRaisesRegex(HunterManagerError, "while watering is active"):
            await manager.run_ffa5_cache_diagnostic()

        manager.client.clear_gatt_caches.assert_not_awaited()
        manager.disconnect.assert_not_awaited()
        manager.connect.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
