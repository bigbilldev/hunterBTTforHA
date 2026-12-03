"""Number platform."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
)

from .entity import HunterEntity


@dataclass(frozen=True, kw_only=True)
class HunterRuntimeNumberDescription(NumberEntityDescription):
    """Description of a per-zone manual runtime setting."""

    zone: int


RUNTIME_DESCRIPTION = NumberEntityDescription(
    key="manual_runtime",
)


def minutes_to_seconds(value: int | float) -> int:
    """Convert the Home Assistant number input from minutes to seconds."""
    return int(value) * 60


def runtime_zones_for_zone_count(zone_count: int) -> tuple[int, ...]:
    """Return the manual-runtime zones supported by this controller."""
    return tuple(zone for zone in (1, 2) if zone <= zone_count)


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up manual runtime settings supported by this Hunter controller."""
    coordinator = entry.runtime_data
    async_add_entities(
        HunterRuntimeNumber(coordinator, zone)
        for zone in runtime_zones_for_zone_count(coordinator.zone_count)
    )


class HunterRuntimeNumber(HunterEntity, NumberEntity):
    """Manual runtime setting for one Hunter valve zone."""

    _attr_native_min_value = 1
    _attr_native_max_value = 60
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator, zone: int = 1):
        if zone not in (1, 2):
            raise ValueError(f"Unsupported Hunter zone: {zone}")
        self._zone = zone
        if zone == 1:
            # Preserve the existing Zone 1 entity name and unique ID.
            description = RUNTIME_DESCRIPTION
        else:
            description = HunterRuntimeNumberDescription(
                key="manual_runtime",
                zone=2,
            )
        super().__init__(coordinator, description)
        if zone == 2:
            # Zone 2 is distinguished in the UI while retaining the same
            # concise setting label as Zone 1.
            self._attr_name = "Zone 2 Manual Runtime Setting"
        else:
            self._attr_name = "Manual Runtime Setting"

    @property
    def unique_id(self) -> str:
        """Keep Zone 1's historical unique ID and isolate Zone 2's ID."""
        address_id = self.coordinator.address.replace(":", "").lower()
        if self._zone == 1:
            return f"{address_id}_manual_runtime"
        return f"{address_id}_zone2_manual_runtime"

    @property
    def native_value(self):
        """Return this zone's configured manual runtime in minutes."""
        return self.coordinator.zone_runtime(getattr(self, "_zone", 1)) / 60

    async def async_set_native_value(self, value):
        """Set this zone's configured manual runtime."""
        await self.coordinator.async_set_manual_runtime(
            self._zone,
            minutes_to_seconds(value),
        )
