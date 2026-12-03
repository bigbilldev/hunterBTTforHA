"""Sensor platform."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import PERCENTAGE
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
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


def format_deadline(value: object) -> datetime | None:
    """Convert a published Unix deadline into a timezone-aware timestamp."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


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
        key="zone1_end_time",
        name="Zone 1 End Time",
        value_key="zone_deadline",
        icon="mdi:clock-end",
        device_class=SensorDeviceClass.TIMESTAMP,
        zone=1,
    ),
    HunterSensorDescription(
        key="zone2_end_time",
        name="Zone 2 End Time",
        value_key="zone_deadline",
        icon="mdi:clock-end",
        device_class=SensorDeviceClass.TIMESTAMP,
        zone=2,
    ),
    HunterSensorDescription(
        key="runtime",
        name="Manual Runtime",
        value_key="runtime",
        icon="mdi:timer-outline",
        zone=1,
    ),
    HunterSensorDescription(
        key="runtime",
        name="Zone 2 Manual Runtime",
        value_key="runtime",
        icon="mdi:timer-outline",
        zone=2,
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


def sensors_for_zone_count(zone_count: int) -> tuple[HunterSensorDescription, ...]:
    """Return only sensor descriptions supported by the controller."""
    return tuple(
        description
        for description in SENSORS
        if description.zone is None or description.zone <= zone_count
    )


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up only the sensors supported by this Hunter controller."""

    coordinator = entry.runtime_data
    address_id = coordinator.address.replace(":", "").lower()

    # Remove retired entities from older integration versions so they do
    # not remain as unavailable/orphaned entries after the platform update.
    entity_registry = er.async_get(hass)
    remaining_unique_id = f"{address_id}_remaining_time"
    remaining_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, remaining_unique_id
    )
    if remaining_entity_id is not None:
        entity_registry.async_remove(remaining_entity_id)

    # Remove the Zone 2 sensor left in the entity registry by earlier
    # integration versions that created it unconditionally for every model.
    if coordinator.zone_count < 2:
        zone2_unique_id = f"{address_id}_zone2_zone2_valve_state"
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, zone2_unique_id
        )
        if entity_id is not None:
            entity_registry.async_remove(entity_id)

    async_add_entities(
        HunterSensor(coordinator, description)
        for description in sensors_for_zone_count(coordinator.zone_count)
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
        if description.value_key == "zone_deadline":
            deadline = self.coordinator.zone_deadline(description.zone or 1)
            return format_deadline(deadline)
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
