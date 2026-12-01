"""
Hunter BTT Home Assistant Integration.

This integration communicates directly with the Hunter BTT irrigation
controller over Bluetooth Low Energy (BLE).

Architecture

Home Assistant
        │
HunterDataUpdateCoordinator
        │
HunterBLEManager
        │
HunterTransactionEngine
        │
HunterConnection
        │
HunterBLEClient
        │
Hunter BTT
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import HunterDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
]


async def async_setup(
    hass: HomeAssistant,
    config: dict,
) -> bool:
    """
    YAML setup is not supported.

    Configuration is performed through the Config Flow.
    """
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> bool:
    """Set up a Hunter controller from a config entry."""
    coordinator = HunterDataUpdateCoordinator(hass, entry)
    entry.runtime_data = coordinator

    # Make the coordinator available before forwarding platforms. If setup
    # fails at any point, remove this reference and close the BLE manager.
    domain_data = hass.data.setdefault(DOMAIN, {})
    domain_data[entry.entry_id] = coordinator

    try:
        await coordinator.async_config_entry_first_refresh()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        # A failed first refresh or partial platform setup must not leave a
        # live BLE manager or stale runtime reference behind. Preserve the
        # original setup exception for Home Assistant's config-entry handler.
        try:
            await coordinator.async_shutdown()
        except Exception:
            _LOGGER.exception(
                "Error shutting down Hunter BTT after setup failure (%s)",
                entry.entry_id,
            )

        if domain_data.get(entry.entry_id) is coordinator:
            domain_data.pop(entry.entry_id, None)
        entry.runtime_data = None
        raise

    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    _LOGGER.info(
        "Hunter BTT integration initialized (%s)",
        coordinator.address,
    )
    return True


async def async_unload_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        coordinator = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        if coordinator is not None:
            await coordinator.async_shutdown()
        entry.runtime_data = None

    return unload_ok


async def async_reload_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> None:
    """Reload a config entry through Home Assistant's config-entry lifecycle."""
    # Do not call async_unload_entry()/async_setup_entry() directly here.
    # ConfigEntries.async_reload owns unload/setup ordering and cleanup.
    reloaded = await hass.config_entries.async_reload(entry.entry_id)
    if not reloaded:
        _LOGGER.warning(
            "Home Assistant could not reload Hunter BTT config entry %s",
            entry.entry_id,
        )


async def async_remove_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> None:
    """Remove integration data after a config entry is deleted."""
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
