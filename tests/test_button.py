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

    async def test_single_zone_exposes_one_start_one_global_stop_and_refresh(self):
        buttons = await self._descriptions(1)
        self.assertEqual(
            [
                (button.key, button.name, button.command, button.zone)
                for button in buttons
            ],
            [
                ("start", "Start Watering", "start", 1),
                ("stop", "Stop Watering", "stop", None),
                ("refresh", "Refresh", "refresh", None),
            ],
        )

    async def test_two_zone_exposes_two_starts_and_one_common_stop(self):
        buttons = await self._descriptions(2)
        self.assertEqual(
            [(button.key, button.name, button.command, button.zone) for button in buttons],
            [
                ("start", "Start Watering Zone 1", "start", 1),
                ("stop", "Stop Watering", "stop", None),
                ("refresh", "Refresh", "refresh", None),
                ("start_zone2", "Start Watering Zone 2", "start", 2),
            ],
        )
        self.assertEqual(sum(button.command == "stop" for button in buttons), 1)
        self.assertEqual(sum(button.command == "start" for button in buttons), 2)


if __name__ == "__main__":
    unittest.main()
