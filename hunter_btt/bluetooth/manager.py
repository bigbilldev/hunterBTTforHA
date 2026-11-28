"""Hunter BTT BLE manager."""

from __future__ import annotations

import inspect
import logging
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..models import HunterState
from ..protocol.ff81 import build_ff81_payload
from ..protocol.second_generation import (
    build_ff83,
    build_ff84,
    merge_android_ff83,
    parse_ff82,
    parse_ff83,
)
from ..protocol.uuids import (
    BATTERY_LEVEL_UUID,
    CLIENT_ID_UUID,
    COMMAND_UUID,
    COUNTDOWN_UUID,
    NOTIFY_UUID,
    PASSCODE_UUID,
    STATUS_NOTIFY_UUID,
    TIME_UUID,
    SECOND_GEN_INIT_NOTIFICATION_UUIDS,
)
from ..protocol.generation import (
    FCC0_SERVICE_UUID,
    SECOND_SERVICE_UUID,
    HunterCapabilities,
    HunterGeneration,
    detect_generation,
    detect_zone_count,
    normalize_android_device_name,
)
from .client import HunterBLEClient
from .connection import HunterConnection
from .transaction import (
    HunterTransactionEngine,
    TransactionError,
    TransactionTimeout,
    TransactionWriteNotPermitted,
)

_LOGGER = logging.getLogger(__name__)


class HunterManagerError(Exception):
    """Raised for Hunter manager errors."""


class HunterBLEManager:
    """Manage BLE connection, GATT identification and transactions."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        passcode: str = "0000",
        zone1_enabled: int = 1,
        zone2_enabled: int = 1,
    ) -> None:
        self._hass = hass
        self.address = address
        self.name = "Hunter BTT"
        self.passcode = passcode
        self._zone_enabled = {1: zone1_enabled, 2: zone2_enabled}
        self.protocol_initialized = False
        self.client = HunterBLEClient(hass, address)
        self.connection = HunterConnection(hass, self.client)
        self.transaction = HunterTransactionEngine(self.connection)

        self._generation = HunterGeneration.UNKNOWN
        self._capabilities = HunterCapabilities(
            generation=HunterGeneration.UNKNOWN,
            zone_count=0,
        )
        self.connected = False
        self._state_callback = None
        self._listeners: set[Any] = set()
        self.state = HunterState()

    @property
    def generation(self) -> HunterGeneration:
        return self._generation

    @property
    def capabilities(self) -> HunterCapabilities:
        return self._capabilities

    @property
    def available(self) -> bool:
        return self.connected

    @property
    def writable_characteristics(self) -> list[dict[str, object]]:
        return self.connection.writable_characteristics

    @property
    def command_properties(self) -> set[str]:
        return self.connection.characteristic_properties(COMMAND_UUID)

    @property
    def control_ready(self) -> bool:
        return (
            self._generation is HunterGeneration.SECOND
            and self.protocol_initialized
            and "write" in self.command_properties
        )

    def command_readiness_issue(self) -> str | None:
        if self._generation is not HunterGeneration.SECOND:
            return "Valve control is currently implemented only for second-generation controllers."
        properties = self.command_properties
        if not properties:
            writable = [
                f"{item['uuid']} (handle={item['handle']}, properties={item['properties']})"
                for item in self.writable_characteristics
            ]
            return (
                "Required FF83 command characteristic is absent from the connected GATT database. "
                "No alternate writable characteristic will be assumed. "
                f"Writable characteristics discovered: {writable or 'none'}."
            )
        if "write" not in properties:
            return (
                "FF83 does not advertise write-with-response, which is required "
                f"for the captured Android command path; properties={sorted(properties)}."
            )
        if not self.protocol_initialized:
            return "Second-generation controller initialization has not completed successfully."
        return None

    def add_listener(self, callback):
        """Register a state listener and return an unsubscribe callback."""
        self._listeners.add(callback)

        def remove_listener() -> None:
            self._listeners.discard(callback)

        return remove_listener

    def register_callback(self, callback) -> None:
        """Compatibility alias for integrations using a single callback."""
        self._state_callback = callback

    async def _notify_state_changed(self) -> None:
        callbacks = set(self._listeners)
        if self._state_callback is not None:
            callbacks.add(self._state_callback)
        for callback in callbacks:
            try:
                result = callback(self.state)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                _LOGGER.exception("Hunter state listener failed")

    @staticmethod
    def _parse_battery_payload(payload: bytes) -> int:
        """Decode the standard 2A19 uint8 battery percentage."""
        if len(payload) != 1:
            raise ValueError(
                f"Battery Level 2A19 must be exactly one byte; received {len(payload)}."
            )
        level = payload[0]
        if level > 100:
            raise ValueError(
                f"Battery Level 2A19 must be 0..100 percent; received {level}."
            )
        return level

    async def _handle_notification(self, uuid: str, payload: bytes) -> None:
        """Cache protocol notifications and update battery telemetry."""
        key = str(uuid).strip().lower()
        value = bytes(payload)
        await self.transaction.notification(key, value)

        if key != BATTERY_LEVEL_UUID:
            return

        try:
            battery = self._parse_battery_payload(value)
        except ValueError as err:
            _LOGGER.warning("Ignoring invalid Hunter battery notification: %s", err)
            return

        if self.state.get("battery") != battery:
            self.state["battery"] = battery
            _LOGGER.debug("Hunter battery level notification: %d%%", battery)
            await self._notify_state_changed()

    async def connect(self) -> None:
        """Connect, enumerate GATT, then identify protocol and zones."""
        if self.connected and self.connection.connected:
            return

        self.protocol_initialized = False
        self.state["protocol_initialized"] = False

        try:
            await self.connection.connect()

            services = set(self.connection.service_uuids)
            characteristics = set(self.connection.characteristic_uuids)

            self._generation = detect_generation(
                service_uuids=services,
                device_name=self.name,
                characteristic_uuids=characteristics,
            )
            if self._generation is HunterGeneration.UNKNOWN:
                raise HunterManagerError(
                    "Unable to identify Hunter protocol generation from "
                    "connected GATT services/characteristics."
                )

            zone_count = detect_zone_count(
                characteristics,
                self._generation,
            )
            if zone_count < 1:
                raise HunterManagerError(
                    f"No supported zones found for "
                    f"{self._generation.value} generation."
                )

            self._capabilities = HunterCapabilities(
                generation=self._generation,
                zone_count=zone_count,
                service_uuid=(
                    SECOND_SERVICE_UUID
                    if self._generation is HunterGeneration.SECOND
                    else FCC0_SERVICE_UUID
                ),
            )

            self.transaction.set_generation(self._generation)

            # Do not infer that FFA0/FFA1 are aliases for FF83. Keep the
            # native command UUID authoritative until packet-level evidence
            # establishes any transport-specific mapping.
            # Discard any FF82 payload retained from a previous connection.
            # Keep the notification subscription active after initialization;
            # notifications remain the live run/stop status channel.
            for notification_uuid in (
                *SECOND_GEN_INIT_NOTIFICATION_UUIDS,
                BATTERY_LEVEL_UUID,
            ):
                self.transaction.clear_notification(notification_uuid)
            _LOGGER.info(
                "Hunter Android 6.1.49 initialization: enable the nine captured "
                "proprietary CCCDs, read the FFA5 client ID, write FF81, then "
                "attempt FF84 clock sync and read/merge/write FF82/FF83 state. "
                "FFA5 is a required FF81 input; no alternate UUID is assumed."
            )
            notification_uuids = (
                SECOND_GEN_INIT_NOTIFICATION_UUIDS
                if self._generation is HunterGeneration.SECOND
                else None
            )
            subscription_status = await self.client.subscribe(
                self._handle_notification,
                notification_uuids=notification_uuids,
            )
            _LOGGER.info(
                "Hunter notification subscription results: %s",
                subscription_status,
            )

            if self._generation is HunterGeneration.SECOND:
                await self._initialize_second_generation_if_supported()
            else:
                self.protocol_initialized = True

            readiness_issue = self.command_readiness_issue()
            if readiness_issue:
                _LOGGER.warning("Hunter valve control is not ready: %s", readiness_issue)

            self.connected = True
            self.state["protocol_initialized"] = self.protocol_initialized
            await self._notify_state_changed()

            _LOGGER.info(
                "Hunter connected: address=%s name=%r generation=%s zones=%d "
                "services=%s",
                self.address,
                normalize_android_device_name(self.name),
                self._generation.value,
                zone_count,
                sorted(services),
            )

        except HunterManagerError:
            self.connected = False
            self.protocol_initialized = False
            try:
                await self.connection.disconnect()
            except Exception:
                pass
            raise
        except Exception as err:
            self.connected = False
            self.protocol_initialized = False
            try:
                await self.connection.disconnect()
            except Exception:
                pass
            raise HunterManagerError(
                f"Unable to connect to Hunter controller: {err}"
            ) from err

    async def _initialize_second_generation_if_supported(self) -> None:
        """Initialize only when the connected GATT transport exposes FF83.

        Some Bluetooth transports expose a different GATT table from the
        native controller. Never guess that another writable UUID is an FF83
        alias. Keep the BLE connection available for supported telemetry,
        but leave valve control unavailable until FF82 and FF83 have been read
        and the merged FF83 initialization write has succeeded.
        """
        self.protocol_initialized = False
        self.state["protocol_initialized"] = False

        if not self.command_properties:
            _LOGGER.warning(
                "Hunter second-generation valve control unavailable: FF83 "
                "was not discovered. GATT inventory: %s",
                self.connection.gatt_inventory,
            )
            return

        try:
            await self._initialize_second_generation()
        except (TransactionTimeout, TransactionError, ValueError) as err:
            _LOGGER.warning(
                "Hunter connected, but second-generation valve control "
                "initialization is incomplete: %s. No FF83 state was written.",
                err,
            )

    async def _synchronize_clock(self) -> None:
        """Write the phone's local time plus one second to FF84.

        Android's connection initialization sends this clock update without
        depending on an FF84 read or using a read response to build the payload.
        Keep clock synchronization explicit and separate from FF82/FF83 state
        synchronization.
        """
        clock_payload = build_ff84(dt_util.now() + timedelta(seconds=1))
        await self.transaction.write(
            TIME_UUID,
            clock_payload,
            response=True,
        )
        _LOGGER.debug("Hunter FF84 clock synchronization written")

    async def _initialize_second_generation(self) -> None:
        """Read FFA5, build FF81, then initialize FF83 from FF82 status.

        Android 6.1.49 reads the six-byte client ID from FFA5 immediately
        before constructing and writing the dynamic FF81 payload. FF84 is
        synchronized best-effort; Android then reads FF82 and FF83, merges
        the observed status into the current FF83 configuration, and writes
        the resulting 12-byte state. Missing FFA5 keeps valve control blocked.
        """
        self.protocol_initialized = False
        self.state["protocol_initialized"] = False

        async with self.transaction.transaction():
            # Android 6.1.49 reads FFA5 immediately before FF81. The six-byte
            # value is the client ID incorporated into the FF81 plaintext.
            # Never substitute FFA0/FFA1 or the all-zero wrapper default.
            client_id_properties = self.connection.characteristic_properties(
                CLIENT_ID_UUID
            )
            if "read" not in client_id_properties:
                raise TransactionError(
                    "Required FFA5 client-ID characteristic is not readable; "
                    "FF81 initialization was not attempted. "
                    f"Discovered properties={sorted(client_id_properties) or 'missing'}."
                )

            client_id = await self.transaction.read(CLIENT_ID_UUID)
            if len(client_id) != 6 or not any(client_id):
                raise ValueError(
                    "FFA5 must return a non-zero six-byte client ID; "
                    f"received {len(client_id)} bytes ({client_id.hex(' ')}). "
                    "FF81 initialization was not attempted."
                )

            ff81_payload = build_ff81_payload(self.passcode, client_id)
            await self.transaction.write(
                PASSCODE_UUID,
                ff81_payload,
                response=True,
            )
            _LOGGER.info(
                "Hunter FF81 initialization packet written using FFA5 client ID (%d bytes)",
                len(ff81_payload),
            )

            # Clock synchronization is best-effort. Some controllers expose
            # FF84 as writable in GATT discovery but reject the ATT write.
            # The transaction layer identifies ATT 0x03 explicitly and never
            # retries that permanent rejection. Neither that rejection nor
            # another clock-sync failure may bypass the FF82/FF83 readiness
            # checks below.
            try:
                await self._synchronize_clock()
            except TransactionWriteNotPermitted as err:
                _LOGGER.warning(
                    "Hunter FF84 clock synchronization is unsupported by "
                    "this controller (ATT 0x03 Write Not Permitted); "
                    "continuing initialization without clock sync: %s",
                    err,
                )
            except Exception as err:
                _LOGGER.warning(
                    "Hunter FF84 best-effort clock synchronization failed; "
                    "continuing with FF82/FF83 initialization: %s",
                    err,
                )

            _LOGGER.info(
                "Hunter initialization phase: FF84 clock attempt complete; "
                "reading FF82 state before FF83 read/merge/write"
            )
            status = parse_ff82(await self.transaction.read(NOTIFY_UUID))
            current_config = parse_ff83(
                await self.transaction.read(COMMAND_UUID)
            )
            merged_config = merge_android_ff83(
                current_config,
                status,
                zone1_enabled=self._zone_enabled[1],
                zone2_enabled=self._zone_enabled[2],
            )
            await self.transaction.write(
                COMMAND_UUID,
                build_ff83(merged_config),
                response=True,
            )

        self.protocol_initialized = True
        self.state["protocol_initialized"] = True
        _LOGGER.info(
            "Hunter second-generation initialization completed: "
            "FF84 clock synchronization attempted (best-effort), "
            "FF82 state read, and FF83 state synchronized"
        )

    async def run_ffa5_cache_diagnostic(self) -> None:
        """Clear both GATT cache layers once, reconnect, and retry FFA5 notify.

        This is an explicit diagnostic action. It must never interrupt an
        active watering run; the normal connect path performs the post-clear
        discovery, inventory logging, and FFA5 notification retry.
        """
        if not self.connected or not self.connection.connected:
            raise HunterManagerError(
                "Connect the Hunter controller before running the GATT cache diagnostic."
            )
        if self._generation is not HunterGeneration.SECOND:
            raise HunterManagerError(
                "The FFA5 GATT cache diagnostic applies only to second-generation controllers."
            )
        if self.state.get("running") or self.state.get("remaining_seconds", 0) > 0:
            raise HunterManagerError(
                "The GATT cache diagnostic is blocked while watering is active."
            )

        # Also inspect the controller's live FF82 state. HA's local state can
        # lag a valve operation initiated directly at the controller.
        try:
            live_status = parse_ff82(await self.transaction.read(NOTIFY_UUID))
        except Exception as err:
            raise HunterManagerError(
                "Unable to verify that both zones are stopped; "
                "refusing to disconnect for the GATT cache diagnostic."
            ) from err
        if live_status.zone1_state != 0x01 or live_status.zone2_state != 0x01:
            raise HunterManagerError(
                "The controller does not report both zones stopped "
                f"(zone1_state=0x{live_status.zone1_state:02X}, "
                f"zone2_state=0x{live_status.zone2_state:02X}); "
                "refusing to disconnect for the GATT cache diagnostic."
            )

        _LOGGER.warning(
            "Hunter explicit FFA5 GATT cache diagnostic starting: address=%s; "
            "the controller will be disconnected and reconnected once",
            self.address,
        )
        await self.client.clear_gatt_caches()
        await self.disconnect()
        await self.connect()
        _LOGGER.warning(
            "Hunter explicit FFA5 GATT cache diagnostic completed: "
            "notification_status=%s native_inventory=%s",
            self.client.notification_status,
            self.client.gatt_inventory,
        )

    async def disconnect(self) -> None:
        try:
            await self.client.unsubscribe()
        except Exception:
            pass
        await self.connection.disconnect()
        self.connected = False
        self.protocol_initialized = False
        self.state["protocol_initialized"] = False
        self.transaction.set_generation(HunterGeneration.UNKNOWN)
        await self._notify_state_changed()

    async def ensure_connected(self) -> None:
        if not self.connected or not self.connection.connected:
            await self.connect()

    async def reconnect(self) -> None:
        await self.connection.reconnect()
        self.connected = False
        await self.connect()

    async def start_zone(self, zone: int, runtime: int) -> None:
        await self.ensure_connected()
        readiness_issue = self.command_readiness_issue()
        if readiness_issue:
            raise HunterManagerError(readiness_issue)
        if runtime <= 0:
            raise HunterManagerError("Runtime must be greater than zero.")
        if zone < 1 or zone > self._capabilities.zone_count:
            raise HunterManagerError(f"Zone {zone} is not supported.")
        await self.transaction.start_zone(zone, runtime)
        self.state["running"] = True
        self.state["active_zone"] = zone
        self.state["remaining_seconds"] = runtime
        await self._notify_state_changed()

    async def stop(self) -> None:
        await self.ensure_connected()
        readiness_issue = self.command_readiness_issue()
        if readiness_issue:
            raise HunterManagerError(readiness_issue)
        await self.transaction.stop()
        self.state["running"] = False
        self.state["active_zone"] = 0
        self.state["remaining_seconds"] = 0
        await self._notify_state_changed()

    async def refresh(self) -> HunterState:
        """Refresh the live values exposed to Home Assistant."""
        await self.refresh_battery()
        return self.state

    async def refresh_battery(self) -> int | None:
        """Read the standard BLE Battery Level characteristic."""
        await self.ensure_connected()
        try:
            value = await self.connection.read(BATTERY_LEVEL_UUID)
            battery = self._parse_battery_payload(value)
        except Exception as err:
            # Battery level is optional telemetry. A transient GATT/proxy read
            # failure must not make the coordinator unavailable or discard the
            # last successfully reported value.
            previous_battery = self.state.get("battery")
            _LOGGER.warning(
                "Optional Hunter battery telemetry read failed: uuid=%s "
                "error_type=%s error=%s; retaining previous value=%s",
                BATTERY_LEVEL_UUID,
                type(err).__name__,
                err,
                previous_battery,
            )
            return previous_battery
        self.state["battery"] = battery
        await self._notify_state_changed()
        return battery

    async def shutdown(self) -> None:
        await self.disconnect()
