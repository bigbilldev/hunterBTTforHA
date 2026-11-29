"""Hunter BTT configuration flow.

Discovery follows the Android application's advertisement approach: identify
controllers from their advertisements, then resolve a connectable BLE device
only when a connection is needed. Remote proxies may advertise a device as
non-connectable while still providing a connectable device later.
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.const import CONF_ADDRESS, CONF_NAME
from homeassistant.data_entry_flow import FlowResult

from .bluetooth.discovery import is_hunter_btt
from .const import (
    CONF_MODEL,
    DOMAIN,
    MODEL_AUTO,
    MODEL_BTT_100,
    MODEL_BTT_200,
)

_LOGGER = logging.getLogger(__name__)
ACTIVE_SCAN_SECONDS = 8
MODEL_OPTIONS = {
    MODEL_AUTO: "Auto-detect from Bluetooth name / GATT",
    MODEL_BTT_100: "Hunter BTT-100 (1 zone)",
    MODEL_BTT_200: "Hunter BTT-200 (2 zones)",
}


def _normalize_address(address: str) -> str:
    """Return a canonical Bluetooth address."""
    return address.strip().upper().replace("-", ":")


class HunterConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a Hunter BTT config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._devices: dict[str, BluetoothServiceInfoBleak] = {}

    def _address_already_configured(self, address: str) -> bool:
        """Catch duplicates even when old entries used another address format."""
        normalized = _normalize_address(address)
        return any(
            _normalize_address(entry.data.get(CONF_ADDRESS, "")) == normalized
            for entry in self.hass.config_entries.async_entries(DOMAIN)
        )

    async def _discover_devices(self) -> dict[str, BluetoothServiceInfoBleak]:
        """Collect Hunter advertisements regardless of connectable flag."""
        try:
            await bluetooth.async_request_active_scan(
                self.hass, duration=ACTIVE_SCAN_SECONDS
            )
        except Exception as err:
            _LOGGER.warning("Hunter active scan request failed: %s", err)

        infos = bluetooth.async_discovered_service_info(
            self.hass, connectable=False
        )
        return {
            info.address: info
            for info in infos
            if is_hunter_btt(info)
        }

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Discover controllers, retaining the original manual fallback."""
        if user_input is not None:
            address = _normalize_address(user_input.get(CONF_ADDRESS, ""))
            if not address:
                return self.async_abort(reason="no_devices_found")

            info = self._devices.get(address)
            if info is None:
                info = self._devices.get(address.replace(":", "-"))

            if self._address_already_configured(address):
                return self.async_abort(reason="already_configured")

            await self.async_set_unique_id(address)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=(info.name if info else None) or f"Hunter BTT {address[-4:]}",
                data={
                    CONF_ADDRESS: address,
                    CONF_NAME: (info.name if info else None) or "Hunter BTT",
                    CONF_MODEL: user_input.get(CONF_MODEL, MODEL_AUTO),
                },
            )

        self._devices = await self._discover_devices()
        fields: dict[Any, Any] = {
            vol.Optional(CONF_MODEL, default=MODEL_AUTO): vol.In(MODEL_OPTIONS),
        }
        if not self._devices:
            fields[vol.Optional(CONF_ADDRESS)] = str
            hint = (
                "Enter the controller Bluetooth address, for example "
                "F0:5E:CD:1C:BB:B4."
            )
        else:
            options = {
                address: f"{info.name or 'Hunter BTT'} ({address})"
                for address, info in self._devices.items()
            }
            fields[vol.Optional(CONF_ADDRESS, description="Bluetooth address")] = vol.In(
                options
            )
            hint = "Select the discovered Hunter controller."

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(fields),
            description_placeholders={"hint": hint},
        )

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> FlowResult:
        """Handle manifest-based Bluetooth discovery."""
        if not is_hunter_btt(discovery_info):
            return self.async_abort(reason="not_supported")

        address = _normalize_address(discovery_info.address)
        if self._address_already_configured(address):
            return self.async_abort(reason="already_configured")

        await self.async_set_unique_id(address)
        self._abort_if_unique_id_configured()
        self._devices = {discovery_info.address: discovery_info}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm a discovered controller and its physical model."""
        info = next(iter(self._devices.values()))
        address = _normalize_address(info.address)
        if user_input is not None:
            return self.async_create_entry(
                title=info.name or f"Hunter BTT {address[-4:]}",
                data={
                    CONF_ADDRESS: address,
                    CONF_NAME: info.name or "Hunter BTT",
                    CONF_MODEL: user_input.get(CONF_MODEL, MODEL_AUTO),
                },
            )

        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema(
                {vol.Optional(CONF_MODEL, default=MODEL_AUTO): vol.In(MODEL_OPTIONS)}
            ),
            description_placeholders={
                "name": info.name or "Hunter BTT",
                "address": info.address,
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Change the configured model without replacing other entry data."""
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            updated_data = dict(entry.data)
            updated_data[CONF_NAME] = user_input[CONF_NAME]
            updated_data[CONF_MODEL] = user_input.get(CONF_MODEL, MODEL_AUTO)
            self.hass.config_entries.async_update_entry(entry, data=updated_data)
            return self.async_abort(reason="reconfigured")

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_NAME,
                        default=entry.data.get(CONF_NAME, "Hunter BTT"),
                    ): str,
                    vol.Optional(
                        CONF_MODEL,
                        default=entry.data.get(CONF_MODEL, MODEL_AUTO),
                    ): vol.In(MODEL_OPTIONS),
                }
            ),
        )
