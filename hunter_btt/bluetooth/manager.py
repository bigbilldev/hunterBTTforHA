"""Hunter BTT BLE manager."""

from __future__ import annotations

import inspect
import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..const import BATTERY_REFRESH_INTERVAL
from ..models import HunterState
from ..countdown import ZoneCountdown
from ..protocol.ff81 import build_ff81_payload
from ..protocol.notifications import decode_countdown
from ..protocol.second_generation import (
    build_ff83,
    build_ff84,
    FF82_ZONE_ACTIVE_STATES,
    FF82_ZONE_CLOSED_STATES,
    merge_android_ff83,
    parse_ff82,
    parse_ff83,
)
from ..protocol.uuids import (
    BATTERY_LEVEL_UUID,
    FIRMWARE_REVISION_UUID,
    CLIENT_ID_UUID,
    COMMAND_UUID,
    ZONE_COUNTDOWN_UUIDS,
    NOTIFY_UUID,
    PASSCODE_UUID,
    TIME_UUID,
    SECOND_GEN_INIT_NOTIFICATION_UUIDS,
)
from ..protocol.generation import (
    FCC0_SERVICE_UUID,
    SECOND_SERVICE_UUID,
    HunterCapabilities,
    HunterGeneration,
    HunterModel,
    detect_generation,
    detect_zone_count,
    identify_model,
    normalize_android_device_name,
)
from .client import HunterBLEClient
from .connection import HunterConnection
from .transaction import (
    HunterTransactionEngine,
    TransactionError,
    TransactionPreempted,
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
        name: str = "Hunter BTT",
    ) -> None:
        self._hass = hass
        self.address = address
        self.name = name or "Hunter BTT"
        self.passcode = passcode
        self._zone_enabled = {1: zone1_enabled, 2: zone2_enabled}
        self.protocol_initialized = False
        self.client = HunterBLEClient(hass, address)
        self.connection = HunterConnection(hass, self.client)
        self.transaction = HunterTransactionEngine(self.connection)
        self.transaction.set_transport_error_callback(self._on_transport_error)
        self._notification_status: dict[str, str] = {}
        self._transport_error_seen = False

        self._generation = HunterGeneration.UNKNOWN
        self._capabilities = HunterCapabilities(
            generation=HunterGeneration.UNKNOWN,
            zone_count=0,
        )
        self.connected = False
        self._state_callback = None
        self._listeners: set[Any] = set()
        self._last_battery_refresh: float | None = None
        self._zone_countdowns = {1: ZoneCountdown(), 2: ZoneCountdown()}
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
        notification_status = getattr(self, "_notification_status", {})
        if notification_status and notification_status.get(NOTIFY_UUID) != "subscribed":
            return (
                "FF82 status notifications are not active; valve STOP cannot "
                "be safely confirmed on this BLE session."
            )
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

    def _publish_countdown_snapshot(self) -> bool:
        """Publish countdown snapshots and materially changed wall-clock deadlines.

        FF8A/FF8F provide independent Zone 1/Zone 2 countdown streams. The local monotonic deadlines keep ticking,
        but the HA-facing deadline is only replaced when synchronization moves
        it by at least two seconds (or when a countdown starts/stops).
        """
        previous_deadlines = dict(
            self.state.get("zone_deadlines", {1: None, 2: None})
        )
        published_deadlines = dict(previous_deadlines)
        self.state["zone_countdowns"] = {
            zone: countdown.remaining_seconds()
            for zone, countdown in self._zone_countdowns.items()
        }
        for zone, countdown in self._zone_countdowns.items():
            candidate = countdown.deadline_timestamp
            previous = previous_deadlines.get(zone)
            if candidate is None:
                published_deadlines[zone] = None
            elif (
                previous is None
                or abs(candidate - float(previous)) >= 2
            ):
                published_deadlines[zone] = int(round(candidate))
        self.state["zone_deadlines"] = published_deadlines
        self.state["zone1_remaining_seconds"] = self.state["zone_countdowns"][1]
        self.state["zone2_remaining_seconds"] = self.state["zone_countdowns"][2]
        return published_deadlines != previous_deadlines

    def _apply_ff82_status(self, status) -> bool:
        """Apply controller-reported per-zone state from an FF82 record."""
        changed = False
        for zone, zone_state in (
            (1, status.zone1_state),
            (2, status.zone2_state),
        ):
            key = f"zone{zone}_valve_state"
            if self.state.get(key) != zone_state:
                self.state[key] = zone_state
                changed = True

        # FF82 is authoritative for valve state. A closed zone invalidates
        # only that zone's countdown; the other zone remains independent.
        if status.zone1_state in FF82_ZONE_CLOSED_STATES:
            self._zone_countdowns[1].stop()
        if status.zone2_state in FF82_ZONE_CLOSED_STATES:
            self._zone_countdowns[2].stop()
        if self._publish_countdown_snapshot():
            changed = True

        zone1_running = status.zone1_state in FF82_ZONE_ACTIVE_STATES
        zone2_running = status.zone2_state in FF82_ZONE_ACTIVE_STATES
        for zone, running in ((1, zone1_running), (2, zone2_running)):
            key = f"zone{zone}_running"
            if self.state.get(key) != running:
                self.state[key] = running
                changed = True

        # Legacy aggregate fields remain available, but they no longer imply
        # that only one valve can be active at a time.
        aggregate_running = zone1_running or zone2_running
        legacy_zone = 1 if zone1_running else 2 if zone2_running else 0
        legacy_remaining = (
            self._zone_countdowns[legacy_zone].remaining_seconds()
            if legacy_zone
            else 0
        )
        if self.state.get("running") != aggregate_running:
            self.state["running"] = aggregate_running
            changed = True
        if self.state.get("active_zone") != legacy_zone:
            self.state["active_zone"] = legacy_zone
            changed = True
        if self.state.get("remaining_seconds") != legacy_remaining:
            self.state["remaining_seconds"] = legacy_remaining
            changed = True

        if changed:
            def state_label(value: int) -> str:
                if value in FF82_ZONE_ACTIVE_STATES:
                    return "open/running"
                if value in FF82_ZONE_CLOSED_STATES:
                    return "closed/stopped"
                return f"unknown(0x{value:02x})"

            _LOGGER.info(
                "Hunter FF82 zone state changed: zone1=%s zone2=%s",
                state_label(status.zone1_state),
                state_label(status.zone2_state),
            )
        return changed

    async def _handle_notification(self, uuid: str, payload: bytes) -> None:
        """Cache protocol notifications and publish live watering state."""
        key = str(uuid).strip().lower()
        value = bytes(payload)
        await self.transaction.notification(key, value)

        if key == BATTERY_LEVEL_UUID:
            try:
                battery = self._parse_battery_payload(value)
            except ValueError as err:
                _LOGGER.warning("Ignoring invalid Hunter battery notification: %s", err)
                return
            if self.state.get("battery") != battery:
                self.state["battery"] = battery
                _LOGGER.debug("Hunter battery level notification: %d%%", battery)
                await self._notify_state_changed()
            return

        if key == NOTIFY_UUID:
            try:
                status = parse_ff82(value)
            except ValueError as err:
                _LOGGER.warning("Ignoring malformed Hunter FF82 notification: %s", err)
                return

            if self._apply_ff82_status(status):
                await self._notify_state_changed()
            return

        if key in ZONE_COUNTDOWN_UUIDS.values():
            zone = next(
                zone_number
                for zone_number, countdown_uuid in ZONE_COUNTDOWN_UUIDS.items()
                if countdown_uuid == key
            )
            try:
                countdown = decode_countdown(value, zone=zone)
            except ValueError as err:
                _LOGGER.warning(
                    "Ignoring malformed Hunter Zone %s countdown (%s): %s",
                    zone,
                    key,
                    err,
                )
                return

            # FF82 remains authoritative for valve state. The characteristic
            # itself supplies the zone identity: FF8A -> Zone 1, FF8F -> Zone 2.
            zone_state = self.state.get(f"zone{zone}_valve_state")
            current_remaining = self._zone_countdowns[zone].remaining_seconds()
            if (
                zone_state in FF82_ZONE_ACTIVE_STATES
                and countdown.remaining_seconds > 0
                and (
                    current_remaining <= 0
                    or countdown.remaining_seconds <= current_remaining
                )
            ):
                self._zone_countdowns[zone].synchronize(countdown.remaining_seconds)
                deadline_changed = self._publish_countdown_snapshot()
                self.state[f"zone{zone}_remaining_seconds"] = (
                    self._zone_countdowns[zone].remaining_seconds()
                )
                if self.state.get("active_zone") == zone:
                    self.state["remaining_seconds"] = (
                        self._zone_countdowns[zone].remaining_seconds()
                    )
                # Ignore completion resets that increase the remaining time.
                # Publish only a material deadline correction, never each tick.
                if deadline_changed:
                    await self._notify_state_changed()

    def _on_transport_error(self, error: BaseException) -> None:
        """Mark the current protocol session unusable after a GATT transport error."""
        self.connected = False
        self.protocol_initialized = False
        self.state["protocol_initialized"] = False
        self._transport_error_seen = True
        self.transaction.invalidate_session()
        _LOGGER.warning(
            "Hunter BLE transport failed; protocol session invalidated: %s",
            error,
        )

    async def connect(self) -> None:
        """Connect, enumerate GATT, then identify protocol and zones."""
        if self.connected and self.connection.connected:
            return

        self.transaction.invalidate_session()
        self._notification_status = {}
        self._transport_error_seen = False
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

            firmware_version = None
            model = (
                HunterModel.SINGLE_PORT
                if self._generation is HunterGeneration.FIRST
                else HunterModel.UNKNOWN
            )
            if self._generation is HunterGeneration.SECOND:
                firmware_properties = self.connection.characteristic_properties(
                    FIRMWARE_REVISION_UUID
                )
                if "read" not in firmware_properties:
                    raise HunterManagerError(
                        "Second-generation firmware revision "
                        f"({FIRMWARE_REVISION_UUID}) is not readable; "
                        f"properties={sorted(firmware_properties) or 'missing'}."
                    )
                firmware_payload = await self.connection.read(FIRMWARE_REVISION_UUID)
                try:
                    firmware_version = (
                        firmware_payload.decode("utf-8").rstrip("\x00").strip()
                    )
                except UnicodeDecodeError as err:
                    raise HunterManagerError("Firmware revision is not valid UTF-8.") from err
                model = identify_model(self._generation, firmware_version)
                if model is HunterModel.UNKNOWN:
                    raise HunterManagerError(
                        f"Unable to classify second-generation firmware {firmware_version!r}."
                    )

            zone_count = detect_zone_count(
                self._generation,
                firmware_version=firmware_version,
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
                model=model,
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
            notification_uuids = (
                SECOND_GEN_INIT_NOTIFICATION_UUIDS
                if self._generation is HunterGeneration.SECOND
                else None
            )
            subscription_status = await self.client.subscribe(
                self._handle_notification,
                notification_uuids=notification_uuids,
            )
            self._notification_status = dict(subscription_status or {})
            if self._generation is HunterGeneration.SECOND:
                if (
                    self._notification_status
                    and self._notification_status.get(NOTIFY_UUID) != "subscribed"
                ):
                    _LOGGER.error(
                        "Hunter FF82 notifications are unavailable; "
                        "second-generation valve control remains disabled: %s",
                        self._notification_status.get(NOTIFY_UUID, "missing status"),
                    )
                else:
                    await self._initialize_second_generation_if_supported()
            else:
                self.protocol_initialized = True

            if self._transport_error_seen or not self.connection.connected:
                raise HunterManagerError(
                    "BLE transport failed during Hunter protocol initialization; "
                    "the session was not marked connected."
                )

            readiness_issue = self.command_readiness_issue()
            if readiness_issue:
                _LOGGER.warning("Hunter valve control is not ready: %s", readiness_issue)

            self.connected = True
            self.state["protocol_initialized"] = self.protocol_initialized
            await self._notify_state_changed()

            _LOGGER.info(
                "Hunter connected: address=%s name=%r generation=%s model=%s zones=%d "
                "services=%s",
                self.address,
                normalize_android_device_name(self.name),
                self._generation.value,
                model.value,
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
                "was not discovered."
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

            status = parse_ff82(await self.transaction.read(NOTIFY_UUID))
            # The initial FF82 read gives the UI a per-zone state before the
            # next live notification arrives.
            self._apply_ff82_status(status)
            current_config = parse_ff83(
                await self.transaction.read(COMMAND_UUID)
            )
            self.transaction.set_ff83_config(current_config)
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
            self.transaction.set_ff83_config(merged_config)

        self.protocol_initialized = True
        self.state["protocol_initialized"] = True
        _LOGGER.info(
            "Hunter second-generation initialization completed: "
            "FF84 clock synchronization attempted (best-effort), "
            "FF82 state read, and FF83 state synchronized"
        )

    async def disconnect(self) -> None:
        self.connected = False
        self.protocol_initialized = False
        self.state["protocol_initialized"] = False
        self._notification_status = {}
        self.transaction.invalidate_session()
        try:
            await self.client.unsubscribe()
        except Exception:
            pass
        await self.connection.disconnect()
        self.transaction.set_generation(HunterGeneration.UNKNOWN)
        await self._notify_state_changed()

    async def ensure_connected(self) -> None:
        if self.connected and self.connection.connected:
            return
        # If the manager lost protocol readiness while the transport still
        # appears connected, force a new GATT session rather than reusing it.
        if self.connection.connected:
            await self.reconnect()
        else:
            await self.connect()

    async def reconnect(self) -> None:
        """Rebuild the BLE transport and the complete Hunter protocol session."""
        await self.disconnect()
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
        other_zone = 2 if zone == 1 else 1
        other_zone_running = bool(self.state.get(f"zone{other_zone}_running")) or (
            self._zone_countdowns[other_zone].remaining_seconds() > 1
        )
        try:
            await self.transaction.start_zone(
                zone,
                runtime,
                other_zone_running=other_zone_running,
            )
        except TransactionPreempted:
            _LOGGER.debug(
                "Hunter Zone %s START confirmation preempted by STOP",
                zone,
            )
            return
        self.state[f"zone{zone}_running"] = True
        self.state["running"] = True
        self.state["active_zone"] = 1 if self.state.get("zone1_running") else 2
        current = self._zone_countdowns[zone].remaining_seconds()
        if current <= 0 or current > runtime:
            self._zone_countdowns[zone].start(runtime)
        self._publish_countdown_snapshot()
        if self.state["active_zone"] == zone:
            self.state["remaining_seconds"] = self._zone_countdowns[zone].remaining_seconds()
        await self._notify_state_changed()


    async def _stop_with_recovery(
        self,
        stop_operation,
        *,
        target: str,
        already_stopped=None,
    ) -> None:
        """Run STOP, recover the entire protocol session once, and retry safely.

        The first STOP is always sent: cached manager state may be stale.
        Only after a complete reconnect (whose initialization reads FF82) may
        an already-closed controller state satisfy the operation without a
        redundant second command.
        """
        try:
            await stop_operation()
            return
        except TransactionWriteNotPermitted:
            # A permanent ATT permission rejection is not a broken session and
            # must not be retried as though reconnecting could change GATT access.
            raise
        except TransactionError as first_error:
            _LOGGER.warning(
                "Hunter STOP for %s was not confirmed; rebuilding BLE session "
                "before one retry: %s",
                target,
                first_error,
            )

        try:
            await self.reconnect()
            readiness_issue = self.command_readiness_issue()
            if readiness_issue:
                raise HunterManagerError(readiness_issue)
            # Manager initialization reads the controller's current FF82 state.
            # Do not infer stopped from a stale pre-reconnect cache.
            if already_stopped is not None and already_stopped():
                _LOGGER.info(
                    "Hunter STOP for %s confirmed by fresh FF82 state after recovery",
                    target,
                )
                return
            await stop_operation()
        except TransactionWriteNotPermitted:
            raise
        except Exception as retry_error:
            self._on_transport_error(retry_error)
            raise HunterManagerError(
                f"STOP for {target} could not be confirmed after BLE recovery: "
                f"{retry_error}"
            ) from retry_error

    async def stop_zone(self, zone: int) -> None:
        """Stop only the requested valve while leaving its peer untouched."""
        await self.ensure_connected()
        readiness_issue = self.command_readiness_issue()
        if readiness_issue:
            raise HunterManagerError(readiness_issue)
        if zone < 1 or zone > self._capabilities.zone_count:
            raise HunterManagerError(f"Zone {zone} is not supported.")
        other_zone = 2 if zone == 1 else 1
        async def stop_selected_zone() -> None:
            # Recompute the peer state after recovery. A captured value from
            # the old BLE session must not clear a peer valve that became
            # active before the retry.
            other_zone_running = bool(
                self.state.get(f"zone{other_zone}_running")
            ) or self._zone_countdowns[other_zone].remaining_seconds() > 1
            await self.transaction.stop_zone(
                zone,
                other_zone_running=other_zone_running,
            )

        await self._stop_with_recovery(
            stop_selected_zone,
            target=f"Zone {zone}",
            already_stopped=lambda: (
                self.state.get(f"zone{zone}_valve_state")
                in FF82_ZONE_CLOSED_STATES
            ),
        )
        self._zone_countdowns[zone].stop()
        self.state[f"zone{zone}_running"] = False
        self.state[f"zone{zone}_remaining_seconds"] = 0
        self._publish_countdown_snapshot()
        self.state["running"] = bool(
            self.state.get("zone1_running") or self.state.get("zone2_running")
        )
        self.state["active_zone"] = (
            1 if self.state.get("zone1_running")
            else 2 if self.state.get("zone2_running")
            else 0
        )
        self.state["remaining_seconds"] = (
            self._zone_countdowns[self.state["active_zone"]].remaining_seconds()
            if self.state["active_zone"]
            else 0
        )
        await self._notify_state_changed()


    async def stop(self) -> None:
        """Stop both zones (global STOP)."""
        await self.ensure_connected()
        readiness_issue = self.command_readiness_issue()
        if readiness_issue:
            raise HunterManagerError(readiness_issue)
        await self._stop_with_recovery(
            self.transaction.stop,
            target="both zones",
            already_stopped=lambda: all(
                self.state.get(f"zone{zone}_valve_state") in FF82_ZONE_CLOSED_STATES
                for zone in (1, 2)
            ),
        )
        for zone in (1, 2):
            self._zone_countdowns[zone].stop()
            self.state[f"zone{zone}_running"] = False
            self.state[f"zone{zone}_remaining_seconds"] = 0
        self.state["running"] = False
        self.state["active_zone"] = 0
        self.state["remaining_seconds"] = 0
        self._publish_countdown_snapshot()
        await self._notify_state_changed()

    async def refresh(self) -> HunterState:
        """Refresh battery telemetry when due; live state is notification-driven."""
        last_refresh = getattr(self, "_last_battery_refresh", None)
        if (
            last_refresh is None
            or time.monotonic() - last_refresh >= BATTERY_REFRESH_INTERVAL.total_seconds()
        ):
            await self.refresh_battery()
        return self.state

    async def refresh_battery(self) -> int | None:
        """Read the standard BLE Battery Level characteristic."""
        await self.ensure_connected()
        # Record the attempt time, including failed optional reads, so a
        # transient GATT error does not trigger another read every watchdog
        # cycle. Explicit refresh_battery calls still force a fresh attempt.
        self._last_battery_refresh = time.monotonic()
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
