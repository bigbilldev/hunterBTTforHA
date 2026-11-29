"""Sensor platform."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import PERCENTAGE

from .entity import HunterEntity
from .protocol.second_generation import (
    FF82_ZONE_ACTIVE_STATES,
    FF82_ZONE_CLOSED_STATES,
 )


def validated_battery_level(value: object) -> int | None:
    """Return a valid BLE battery percentage, or None for invalid data."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= 100 else None


def format_duration(value: object) -> str | None:
    """Format a non-negative seconds value as MM:SS for the HA UI."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0:
        return None
    total_seconds = int(value)
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


def format_valve_state(value: object) -> str:
    """Format an FF82 zone state as controller-reported valve state."""
    if value in FF82_ZONE_ACTIVE_STATES:
        return "Open"
    if value in FF82_ZONE_CLOSED_STATES:
        return "Closed"
    return "Unknown"


@dataclass(frozen=True, kw_only=True)
class HunterSensorDescription(SensorEntityDescription):
    """Description of a Hunter BTT sensor."""

    value_key: str
    zone: int | None = None


SENSORS = (
    HunterSensorDescription(
        key="battery",
        name="Battery Level",
        value_key="battery",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
    ),
    HunterSensorDescription(
        key="remaining_time",
        name="Remaining Time",
        value_key="remaining_seconds",
        icon="mdi:timer-outline",
    ),
    HunterSensorDescription(
        key="runtime",
        name="Manual Runtime",
        value_key="runtime",
        icon="mdi:timer-outline",
        zone=1,
    ),
    HunterSensorDescription(
        key="zone1_valve_state",
        name="Zone 1 Valve State",
        value_key="zone1_valve_state",
        icon="mdi:valve",
        zone=1,
    ),
    HunterSensorDescription(
        key="zone2_valve_state",
        name="Zone 2 Valve State",
        value_key="zone2_valve_state",
        icon="mdi:valve",
        zone=2,
    ),
)


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up Hunter BTT sensors."""

    coordinator = entry.runtime_data

    async_add_entities(
        HunterSensor(coordinator, desc)
        for desc in SENSORS
    )


class HunterSensor(HunterEntity, SensorEntity):
    """Hunter BTT sensor."""

    entity_description: HunterSensorDescription

    @property
    def native_value(self):
        """Return the current sensor value."""

        description = self.entity_description

        if description.value_key == "runtime":
            return format_duration(
                self.coordinator.zone_runtime(description.zone or 1)
            )
        if description.value_key.endswith("_valve_state"):
            return format_valve_state(
                self.coordinator.data.get(description.value_key)
            )

        value = self.coordinator.data.get(description.value_key)
        if description.value_key == "battery":
            # BLE Battery Level is a percentage; reject malformed values.
            return validated_battery_level(value)
        if description.value_key == "remaining_seconds":
            return format_duration(value)
        return value

    @property
    def extra_state_attributes(self):
        """Expose the raw FF82 byte behind a displayed valve state."""
        key = self.entity_description.value_key
        if key.endswith("_valve_state"):
            return {"ff82_state_code": self.coordinator.data.get(key)}
        return None
