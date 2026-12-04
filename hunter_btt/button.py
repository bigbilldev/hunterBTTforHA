"""Button platform."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription

from .entity import HunterEntity


@dataclass(frozen=True, kw_only=True)
class HunterButtonDescription(ButtonEntityDescription):
    """Description of a Hunter BTT button."""

    command: str
    zone: int | None = None


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up Hunter BTT buttons."""
    coordinator = entry.runtime_data
    buttons = [
        HunterButtonDescription(
            key="start",
            name=(
                "Start Watering Zone 1"
                if coordinator.zone_count > 1
                else "Start Watering"
            ),
            command="start",
            zone=1,
        ),
        HunterButtonDescription(
            key="stop",
            name="Stop All Watering",
            command="stop",
        ),
        HunterButtonDescription(
            key="stop_zone1",
            name="Stop Watering Zone 1",
            command="stop_zone",
            zone=1,
        ),
        HunterButtonDescription(
            key="refresh",
            name="Refresh",
            command="refresh",
        ),
    ]

    if coordinator.zone_count > 1:
        buttons.extend(
            (
                HunterButtonDescription(
                    key="start_zone2",
                    name="Start Watering Zone 2",
                    command="start",
                    zone=2,
                ),
                HunterButtonDescription(
                    key="stop_zone2",
                    name="Stop Watering Zone 2",
                    command="stop_zone",
                    zone=2,
                ),
            )
        )

    async_add_entities(HunterButton(coordinator, desc) for desc in buttons)


class HunterButton(HunterEntity, ButtonEntity):
    """Hunter BTT button."""

    entity_description: HunterButtonDescription

    async def async_press(self) -> None:
        """Handle a button press."""
        command = self.entity_description.command

        if command == "start":
            zone = self.entity_description.zone or 1
            runtime = self.coordinator.zone_runtime(zone)
            if runtime <= 0:
                runtime = 60
            await self.coordinator.async_start_zone(zone, runtime)

        elif command == "stop":
            await self.coordinator.async_stop()

        elif command == "stop_zone":
            await self.coordinator.async_stop_zone(
                self.entity_description.zone or 1
            )

        elif command == "refresh":
            await self.coordinator.async_request_refresh()
