"""Regression tests for Hunter BTT config-entry lifecycle handling."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from hunter_btt import async_reload_entry, async_setup_entry
from hunter_btt.const import CONF_ADDRESS, DOMAIN


class ConfigEntryLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def make_entry(self):
        return SimpleNamespace(
            entry_id="hunter-entry",
            data={CONF_ADDRESS: "AA:BB:CC:DD:EE:FF"},
            options={},
            runtime_data=None,
            async_on_unload=Mock(),
            add_update_listener=Mock(return_value=Mock()),
        )

    async def test_setup_failure_shuts_down_coordinator_and_clears_runtime_data(self):
        entry = self.make_entry()
        coordinator = SimpleNamespace(
            address="AA:BB:CC:DD:EE:FF",
            async_config_entry_first_refresh=AsyncMock(
                side_effect=RuntimeError("initial refresh failed")
            ),
            async_shutdown=AsyncMock(),
        )
        hass = SimpleNamespace(
            data={},
            config_entries=SimpleNamespace(
                async_forward_entry_setups=AsyncMock()
            ),
        )

        with patch("hunter_btt.HunterDataUpdateCoordinator", return_value=coordinator):
            with self.assertRaisesRegex(RuntimeError, "initial refresh failed"):
                await async_setup_entry(hass, entry)

        coordinator.async_shutdown.assert_awaited_once()
        self.assertIsNone(entry.runtime_data)
        self.assertNotIn(entry.entry_id, hass.data[DOMAIN])
        hass.config_entries.async_forward_entry_setups.assert_not_awaited()

    async def test_reload_delegates_to_home_assistant_config_entry_manager(self):
        entry = self.make_entry()
        config_entries = SimpleNamespace(async_reload=AsyncMock(return_value=True))
        hass = SimpleNamespace(config_entries=config_entries)

        await async_reload_entry(hass, entry)

        config_entries.async_reload.assert_awaited_once_with(entry.entry_id)

    async def test_failed_reload_is_logged_without_unhandled_exception(self):
        entry = self.make_entry()
        config_entries = SimpleNamespace(async_reload=AsyncMock(return_value=False))
        hass = SimpleNamespace(config_entries=config_entries)

        with self.assertLogs("hunter_btt", level="WARNING"):
            await async_reload_entry(hass, entry)

        config_entries.async_reload.assert_awaited_once_with(entry.entry_id)


if __name__ == "__main__":
    unittest.main()
