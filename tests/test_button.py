"""Tests for model-specific Hunter button exposure."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from hunter_btt.button import async_setup_entry


class ButtonSetupTests(unittest.IsolatedAsyncioTestCase):
    async def _descriptions(self, zone_count):
        added = []
        entry = SimpleNamespace(runtime_data=SimpleNamespace(zone_count=zone_count))
        with patch(
            "hunter_btt.button.HunterButton",
            side_effect=lambda coordinator, desc: desc,
        ):
            await async_setup_entry(
                None, entry, lambda entities: added.extend(entities)
            )
        return added

    async def test_single_zone_exposes_zone_labeled_start_and_stop_without_stop_all(self):
        buttons = await self._descriptions(1)
        self.assertEqual(
            [
                (button.key, button.name, button.command, button.zone)
                for button in buttons
            ],
            [
                ("start", "Start Watering Zone 1", "start", 1),
                ("stop_zone1", "Stop Watering Zone 1", "stop_zone", 1),
                ("refresh", "Refresh", "refresh", None),
            ],
        )
        self.assertFalse(any(button.command == "stop" for button in buttons))

    async def test_two_zone_exposes_zone_controls_and_global_stop(self):
        buttons = await self._descriptions(2)
        self.assertEqual(
            [
                (button.key, button.name, button.command, button.zone)
                for button in buttons
            ],
            [
                ("start", "Start Watering Zone 1", "start", 1),
                ("stop_zone1", "Stop Watering Zone 1", "stop_zone", 1),
                ("refresh", "Refresh", "refresh", None),
                ("stop", "Stop All Watering", "stop", None),
                ("start_zone2", "Start Watering Zone 2", "start", 2),
                ("stop_zone2", "Stop Watering Zone 2", "stop_zone", 2),
            ],
        )
        self.assertEqual(sum(button.command == "start" for button in buttons), 2)
        self.assertEqual(sum(button.command == "stop_zone" for button in buttons), 2)
        self.assertEqual(sum(button.command == "stop" for button in buttons), 1)


if __name__ == "__main__":
    unittest.main()
