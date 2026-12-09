"""Hunter BTT transaction engine.

Second-generation manual control follows the native Android BLE sequence:
1. Write the requested runtime to FF86 (zone 1) or FF8B (zone 2).
2. Await the GATT write response.
3. Write a complete 12-byte FF83 state record with the requested zone's
   manual-enable flag set, preserving the other zone when it is running.
4. Confirm the requested zone through its own FF8A/FF8F countdown and FF82 state.

Individual STOP clears only the selected zone's manual flag. Global STOP clears
both flags. STOP remains safety-priority and preempts a pending START.

Second-generation connection initialization is performed by the BLE manager.
It reads the current six-byte client ID from FFA5 and builds the FF81 payload
dynamically, then performs the captured FF82/FF83/FF84 initialization flow.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from typing import Awaitable, Callable

from bleak.exc import BleakError

from ..protocol.generation import HunterGeneration
from ..protocol.notifications import decode_countdown
from ..protocol.second_generation import (
    FF82_ZONE_ACTIVE_STATES,
    FF82_ZONE_CLOSED_STATES,
    FF83Config,
    build_ff83,
    parse_ff82,
    parse_ff83,
)
from ..protocol.uuids import (
    COMMAND_UUID,
    ZONE_COUNTDOWN_UUIDS,
    NOTIFY_UUID,
    ZONE_CONFIG_UUID,
)

_LOGGER = logging.getLogger(__name__)

FF83_UUID = COMMAND_UUID
MAX_RUNTIME = 3600
MAX_RETRIES = 2

# Captured FF86 duration-write structure. The runtime occupies zmHour,
# zmMinute and zmSecond (bytes 11..13) in Second_86_Protocol.a().
# The capture confirms this 0x7f ztmDays variant for a 10-minute run. It also
# contains a successful 10-second run with byte 2 set to 0x04; the reason for
# that state difference is unresolved, so do not infer that 0x7f is universal.
_DURATION_TEMPLATE = bytes.fromhex(
    "04 01 7f ff ff ff ff 00 ff ff ff 00 00 00 00 1e 00"
)


class TransactionError(RuntimeError):
    """A Hunter BLE transaction failed."""


class TransactionWriteNotPermitted(TransactionError):
    """The controller explicitly rejected a GATT write with ATT 0x03."""


class TransactionReadNotPermitted(TransactionError):
    """The controller explicitly rejected a GATT read with ATT 0x02."""


class TransactionTimeout(TransactionError):
    """A Hunter BLE transaction timed out."""


class TransactionPreempted(TransactionError):
    """A pending START confirmation was preempted by an explicit STOP."""


class TransactionSessionInvalidated(TransactionError):
    """A notification waiter or operation belongs to an obsolete BLE session."""


class NotificationWaiter:
    """One-shot waiter for a notification newer than a captured sequence."""

    def __init__(self, engine, uuid: str, after_sequence: int) -> None:
        self.engine = engine
        self.uuid = uuid
        self.after_sequence = after_sequence
        self.session_epoch = engine._session_epoch
        self.future = asyncio.get_running_loop().create_future()

    async def wait(self, timeout: float = 8.0) -> bytes:
        try:
            return await asyncio.wait_for(asyncio.shield(self.future), timeout)
        except TimeoutError as err:
            raise TransactionTimeout(
                f"Timed out waiting for a fresh notification from {self.uuid}."
            ) from err
        finally:
            self.close()

    def close(self) -> None:
        waiters = self.engine._notification_waiters.get(self.uuid)
        if waiters is not None:
            waiters.discard(self)
            if not waiters:
                self.engine._notification_waiters.pop(self.uuid, None)
        if not self.future.done():
            self.future.cancel()


def _is_att_write_not_permitted(error: BaseException) -> bool:
    """Identify the controller's permanent ATT Write Not Permitted rejection."""
    current: BaseException | None = error
    visited: set[int] = set()
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        message = str(current).casefold()
        if "write not permitted" in message:
            return True
        if (
            ("error=3" in message or "error = 3" in message or "0x03" in message)
            and ("att" in message or "write" in message)
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


def _is_att_read_not_permitted(error: BaseException) -> bool:
    """Identify the controller's permanent ATT Read Not Permitted rejection."""
    current: BaseException | None = error
    visited: set[int] = set()
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        message = str(current).casefold()
        if "read not permitted" in message:
            return True
        if (
            ("error=2" in message or "error = 2" in message or "0x02" in message)
            and ("att" in message or "read" in message)
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


def _hms(seconds: int) -> tuple[int, int, int]:
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours > 255:
        raise TransactionError("Runtime exceeds the 1-byte hour field.")
    return hours, minutes, seconds


def build_zone_duration_packet(runtime_seconds: int) -> bytes:
    """Encode the captured 17-byte Second_86 manual duration packet.

    Source field order: ais/Second_86_Protocol.java. Captured examples for
    10 seconds, 35 seconds, 10 minutes and 10 hours place the runtime in
    zmHour/zmMinute/zmSecond (offsets 11, 12 and 13).
    """
    if not 0 < runtime_seconds <= MAX_RUNTIME:
        raise TransactionError(
            f"Runtime must be between 1 and {MAX_RUNTIME} seconds."
        )
    hours, minutes, seconds = _hms(runtime_seconds)
    packet = bytearray(_DURATION_TEMPLATE)
    packet[11:14] = bytes((hours, minutes, seconds))
    return bytes(packet)


_DEFAULT_FF83_CONFIG = parse_ff83(
    bytes.fromhex("01 00 01 01 00 01 01 00 00 00 00 00")
)


def build_zone_command_packet(
    current: FF83Config,
    zone: int,
    *,
    running: bool,
    other_zone_running: bool | None = None,
) -> bytes:
    """Build an individual-zone FF83 state update without disturbing its peer.

    The Android app writes the complete 12-byte FF83 state. For an individual
    operation, only the selected zone's manual flag is changed; the other
    zone's flag is retained or explicitly synchronized from its live state.
    All unrelated configuration bytes are preserved.
    """
    if zone not in (1, 2):
        raise TransactionError(f"Unsupported zone {zone}.")
    other_running = other_zone_running
    if zone == 1:
        config = replace(
            current,
            zone1_enable_manual=running,
            zone2_enable_manual=(
                current.zone2_enable_manual if other_running is None else other_running
            ),
            special_setting=0,
        )
    else:
        config = replace(
            current,
            zone1_enable_manual=(
                current.zone1_enable_manual if other_running is None else other_running
            ),
            zone2_enable_manual=running,
            special_setting=0,
        )
    return build_ff83(config)


def build_global_stop_packet(current: FF83Config) -> bytes:
    """Clear both manual-enable flags while preserving all other FF83 fields."""
    return build_ff83(
        replace(
            current,
            zone1_enable_manual=False,
            zone2_enable_manual=False,
            special_setting=0,
        )
    )


def build_start_arm_packet(
    zone: int,
    runtime_seconds: int,
    current: FF83Config | None = None,
    *,
    other_zone_running: bool | None = None,
) -> bytes:
    """Build a complete FF83 state packet for an individual-zone START."""
    if not 0 < runtime_seconds <= MAX_RUNTIME:
        raise TransactionError(
            f"Runtime must be between 1 and {MAX_RUNTIME} seconds."
        )
    return build_zone_command_packet(
        current or _DEFAULT_FF83_CONFIG,
        zone,
        running=True,
        other_zone_running=other_zone_running,
    )


def build_stop_packet(current: FF83Config | None = None) -> bytes:
    """Build the native global STOP state packet (not the legacy opcode capture)."""
    return build_global_stop_packet(current or _DEFAULT_FF83_CONFIG)


class HunterTransactionEngine:
    """Serialize Hunter protocol operations."""

    def __init__(self, connection) -> None:
        self._connection = connection
        self._lock = asyncio.Lock()
        # STOP is safety-priority: it signals a START that is holding the
        # transaction lock while waiting for FF8A/FF82 confirmation.
        self._stop_requested = asyncio.Event()
        self._ack_event = asyncio.Event()
        self._last_ack: bytes | None = None
        self._notifications: dict[str, bytes] = {}
        self._notification_events: dict[str, asyncio.Event] = {}
        self._notification_sequence: dict[str, int] = {}
        self._notification_waiters: dict[str, set[NotificationWaiter]] = {}
        self._ff83_write_sequence = 0
        self._generation = HunterGeneration.UNKNOWN
        self._ff83_config: FF83Config | None = None
        self._session_epoch = 0
        self._transport_error_callback = None

    def set_transport_error_callback(self, callback) -> None:
        """Register the manager-owned handler for a broken BLE transport."""
        self._transport_error_callback = callback

    def _notify_transport_error(self, error: BaseException) -> None:
        """Invalidate this session and notify the manager without reconnecting."""
        self.invalidate_session()
        callback = self._transport_error_callback
        if callback is not None:
            callback(error)

    def invalidate_session(self) -> None:
        """Invalidate cached protocol data and wake all waiters from this session."""
        self._session_epoch += 1
        invalidated = TransactionSessionInvalidated(
            "Hunter BLE session changed; discard the pending transaction."
        )
        for waiters in tuple(self._notification_waiters.values()):
            for waiter in tuple(waiters):
                if not waiter.future.done():
                    waiter.future.set_exception(invalidated)
                    # A write may fail before its caller reaches waiter.wait().
                    # Retrieve the exception to avoid an unobserved-Future
                    # warning; an eventual await still receives the exception.
                    waiter.future.add_done_callback(
                        lambda future: (
                            future.exception()
                            if not future.cancelled()
                            else None
                        )
                    )
        self._notification_waiters.clear()
        self._notifications.clear()
        self._notification_sequence.clear()
        self._notification_events.clear()
        self._last_ack = None
        self._ack_event.clear()
        self._ff83_config = None

    def set_ff83_config(self, config: FF83Config | bytes) -> None:
        """Seed or replace the latest complete FF83 state used for safe merges."""
        self._ff83_config = (
            parse_ff83(config) if isinstance(config, bytes) else config
        )

    def _require_ff83_config(self) -> FF83Config:
        if self._ff83_config is None:
            raise TransactionError(
                "Current FF83 configuration is unavailable; refusing to send "
                "a partial or guessed zone-control state."
            )
        return self._ff83_config

    @property
    def generation(self) -> HunterGeneration:
        return self._generation

    def set_generation(self, generation) -> None:
        value = getattr(generation, "value", generation)
        try:
            self._generation = HunterGeneration(str(value).strip().lower())
        except ValueError:
            self._generation = HunterGeneration.UNKNOWN

    def set_ff83_enabled(self, enabled: bool) -> None:
        """Compatibility API retained for existing manager/config code."""
        self.set_generation(
            HunterGeneration.SECOND if enabled else HunterGeneration.FIRST
        )

    async def notification(self, uuid: str, payload: bytes) -> None:
        """Cache a characteristic notification and wake its waiter."""
        key = str(uuid).strip().lower()
        value = bytes(payload)
        self._notifications[key] = value
        sequence = self._notification_sequence.get(key, 0) + 1
        self._notification_sequence[key] = sequence
        self._last_ack = value
        self._ack_event.set()
        event = self._notification_events.get(key)
        if event is not None:
            event.set()
        for waiter in tuple(self._notification_waiters.get(key, ())):
            if (
                waiter.session_epoch == self._session_epoch
                and sequence > waiter.after_sequence
                and not waiter.future.done()
            ):
                waiter.future.set_result(value)

    def register_notification_waiter(self, uuid: str) -> NotificationWaiter:
        """Register before issuing a command so only later notifications qualify."""
        key = str(uuid).strip().lower()
        waiter = NotificationWaiter(
            self,
            key,
            self._notification_sequence.get(key, 0),
        )
        self._notification_waiters.setdefault(key, set()).add(waiter)
        return waiter

    def clear_notification(self, uuid: str) -> None:
        """Discard a cached value before starting a new BLE subscription."""
        key = str(uuid).strip().lower()
        self._notifications.pop(key, None)
        event = self._notification_events.get(key)
        if event is not None:
            event.clear()

    async def wait_for_notification(
        self,
        uuid: str,
        *,
        timeout: float = 8.0,
        after_sequence: int | None = None,
    ) -> bytes:
        """Wait for a notification, optionally requiring a newer sequence.

        The legacy no-cursor form may consume the latest cache entry. Command
        confirmations must pass a cursor captured before the command write.
        """
        key = str(uuid).strip().lower()
        if after_sequence is None:
            cached = self._notifications.get(key)
            if cached is not None:
                return cached
            after_sequence = self._notification_sequence.get(key, 0)
        waiter = NotificationWaiter(self, key, after_sequence)
        self._notification_waiters.setdefault(key, set()).add(waiter)
        return await waiter.wait(timeout)

    @asynccontextmanager
    async def transaction(self):
        async with self._lock:
            self._ack_event.clear()
            self._last_ack = None
            yield

    async def read(self, uuid: str) -> bytes:
        """Read once; a broken transport is recovered by the manager as a whole."""
        try:
            await self._connection.ensure_connection()
            return await self._connection.client.read(uuid)
        except BleakError as err:
            if _is_att_read_not_permitted(err):
                _LOGGER.warning(
                    "Hunter BLE read rejected by controller: uuid=%s "
                    "ATT error=0x02 (Read Not Permitted); not retrying: %s",
                    uuid,
                    err,
                )
                raise TransactionReadNotPermitted(
                    f"Controller rejected read from {uuid} "
                    "(ATT 0x02 Read Not Permitted); retry suppressed."
                ) from err
            self._notify_transport_error(err)
            raise TransactionError(f"Failed reading {uuid}; BLE session invalidated.") from err

    async def write(
        self,
        uuid: str,
        payload: bytes,
        *,
        response: bool | None = None,
    ) -> None:
        target = str(uuid).strip().lower()
        if target == FF83_UUID.lower():
            if self._generation is not HunterGeneration.SECOND:
                raise TransactionError(
                    "FF83 write blocked: controller is not second-generation."
                )
            if len(payload) != 12:
                raise TransactionError(
                    "Second-generation FF83 writes must contain exactly 12 bytes."
                )

        is_ff83 = target == FF83_UUID.lower()
        write_id = None
        command_name = None
        if is_ff83:
            self._ff83_write_sequence += 1
            write_id = self._ff83_write_sequence
            command_payload = bytes(payload)
            command_name = "FF83_STATE"

        attempt = 0

        async def operation() -> None:
            nonlocal attempt
            attempt += 1
            await self._connection.ensure_connection()
            started_at = datetime.now(timezone.utc)
            if is_ff83:
                handle_getter = getattr(
                    self._connection.client,
                    "characteristic_handle",
                    None,
                )
                handle = handle_getter(target) if callable(handle_getter) else None
                _LOGGER.info(
                    "Hunter FF83 write begin at=%s write_id=%d attempt=%d/%d "
                    "command=%s handle=%s response=%s payload=%s "
                    "ff82_sequence=%d ff8a_sequence=%d ff8f_sequence=%d",
                    started_at.isoformat(timespec="milliseconds"),
                    write_id,
                    attempt,
                    MAX_RETRIES + 1,
                    command_name,
                    handle,
                    response,
                    bytes(payload).hex(" "),
                    self._notification_sequence.get(NOTIFY_UUID, 0),
                    self._notification_sequence.get(ZONE_COUNTDOWN_UUIDS[1], 0),
                    self._notification_sequence.get(ZONE_COUNTDOWN_UUIDS[2], 0),
                )
            try:
                await self._connection.client.write(
                    uuid,
                    payload,
                    response=response,
                )
            except Exception as err:
                if is_ff83:
                    failed_at = datetime.now(timezone.utc)
                    _LOGGER.warning(
                        "Hunter FF83 write failed at=%s write_id=%d attempt=%d "
                        "command=%s elapsed_ms=%d error=%s",
                        failed_at.isoformat(timespec="milliseconds"),
                        write_id,
                        attempt,
                        command_name,
                        round((failed_at - started_at).total_seconds() * 1000),
                        err,
                        exc_info=True,
                    )
                raise
            if is_ff83:
                completed_at = datetime.now(timezone.utc)
                _LOGGER.info(
                    "Hunter FF83 write completed at=%s write_id=%d attempt=%d "
                    "command=%s elapsed_ms=%d",
                    completed_at.isoformat(timespec="milliseconds"),
                    write_id,
                    attempt,
                    command_name,
                    round((completed_at - started_at).total_seconds() * 1000),
                )

        await self._retry(
            operation,
            uuid=target,
            response=response,
            payload_length=len(payload),
        )
        if is_ff83:
            self._ff83_config = parse_ff83(bytes(payload))

    async def _wait_for_start_notification(
        self,
        waiter: NotificationWaiter,
        *,
        timeout: float,
    ) -> bytes:
        """Wait for a start confirmation, but let STOP preempt immediately."""
        if self._stop_requested.is_set():
            raise TransactionPreempted("START confirmation preempted by STOP.")
        notification_task = asyncio.create_task(waiter.wait(timeout=timeout))
        stop_task = asyncio.create_task(self._stop_requested.wait())
        try:
            done, _ = await asyncio.wait(
                (notification_task, stop_task),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_task in done and self._stop_requested.is_set():
                raise TransactionPreempted("START confirmation preempted by STOP.")
            return await notification_task
        finally:
            for task in (notification_task, stop_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(
                notification_task,
                stop_task,
                return_exceptions=True,
            )

    async def start_zone(
        self,
        zone: int,
        runtime_seconds: int,
        *,
        other_zone_running: bool | None = None,
    ) -> None:
        """Start one zone while preserving the other zone's current FF83 state."""
        if self._generation is not HunterGeneration.SECOND:
            raise TransactionError(
                "START currently requires the second-generation protocol."
            )
        if zone not in ZONE_CONFIG_UUID:
            raise TransactionError(f"Unsupported zone {zone}.")

        duration_payload = build_zone_duration_packet(runtime_seconds)
        config_uuid = ZONE_CONFIG_UUID[zone]
        countdown_uuid = ZONE_COUNTDOWN_UUIDS[zone]

        async with self.transaction():
            current_config = self._require_ff83_config()
            arm_payload = build_start_arm_packet(
                zone,
                runtime_seconds,
                current_config,
                other_zone_running=other_zone_running,
            )
            # Preserve the captured write order. Register both confirmation
            # waiters immediately before ARM so no pre-command cache can pass.
            await self.write(config_uuid, duration_payload, response=True)
            if self._stop_requested.is_set():
                raise TransactionPreempted("START preempted before FF83 ARM by STOP.")
            ff82_waiter = self.register_notification_waiter(NOTIFY_UUID)
            countdown_waiter = self.register_notification_waiter(countdown_uuid)
            try:
                await self.write(FF83_UUID, arm_payload, response=True)
                # The zone is identified by the notification characteristic;
                # wait only on this zone's FF8A/FF8F stream.
                confirmation_deadline = asyncio.get_running_loop().time() + 8.0
                while True:
                    remaining_wait = confirmation_deadline - asyncio.get_running_loop().time()
                    if remaining_wait <= 0:
                        raise TransactionTimeout(
                            f"Timed out waiting for a fresh Zone {zone} "
                            f"countdown notification from {countdown_uuid}."
                        )
                    countdown_payload = await self._wait_for_start_notification(
                        countdown_waiter,
                        timeout=remaining_wait,
                    )
                    try:
                        countdown = decode_countdown(countdown_payload, zone=zone)
                    except ValueError:
                        # Ignore non-runtime/control frames on the stream and
                        # wait for the next fresh protocol record.
                        countdown_waiter = self.register_notification_waiter(
                            countdown_uuid
                        )
                        continue
                    in_runtime_window = (
                        max(0, runtime_seconds - 3)
                        <= countdown.remaining_seconds
                        <= runtime_seconds
                    )
                    if not in_runtime_window:
                        # Ignore an initial transition/idle frame and wait
                        # for the next fresh frame on this zone's own stream.
                        countdown_waiter = self.register_notification_waiter(
                            countdown_uuid
                        )
                        continue
                    break
                status_payload = await self._wait_for_start_notification(
                    ff82_waiter,
                    timeout=8.0,
                )
                status = parse_ff82(status_payload)
                zone_state = status.zone1_state if zone == 1 else status.zone2_state
                if zone_state not in FF82_ZONE_ACTIVE_STATES:
                    raise TransactionError(
                        f"FF82 did not confirm Zone {zone} running after START."
                    )
            finally:
                ff82_waiter.close()
                countdown_waiter.close()


    async def stop_zone(
        self,
        zone: int,
        *,
        other_zone_running: bool | None = None,
    ) -> None:
        """Stop one zone and require FF82 confirmation without stopping its peer."""
        if self._generation is not HunterGeneration.SECOND:
            raise TransactionError(
                "STOP currently requires the second-generation protocol."
            )
        if zone not in (1, 2):
            raise TransactionError(f"Unsupported zone {zone}.")
        await self._stop_zones(zone, other_zone_running=other_zone_running)

    async def stop(self) -> None:
        """Global STOP: clear both zone manual flags and confirm both are stopped."""
        if self._generation is not HunterGeneration.SECOND:
            raise TransactionError(
                "STOP currently requires the second-generation protocol."
            )
        await self._stop_zones(None)

    async def _stop_zones(
        self,
        zone: int | None,
        *,
        other_zone_running: bool | None = None,
    ) -> None:
        # Signal before acquiring the shared lock. STOP retains priority over a
        # START waiting for FF8A/FF8F or FF82 confirmation.
        self._stop_requested.set()
        async with self.transaction():
            self._stop_requested.clear()
            current = self._require_ff83_config()
            payload = (
                build_global_stop_packet(current)
                if zone is None
                else build_zone_command_packet(
                    current,
                    zone,
                    running=False,
                    other_zone_running=other_zone_running,
                )
            )
            waiter = self.register_notification_waiter(NOTIFY_UUID)
            try:
                await self.write(FF83_UUID, payload, response=True)
                # Individual STOP confirms only the requested zone. Global
                # STOP confirms both zones; either operation accepts the peer
                # remaining active when that is the intended state.
                for _ in range(4):
                    status_payload = await waiter.wait(timeout=5.0)
                    status = parse_ff82(status_payload)
                    zone1_stopped = status.zone1_state in FF82_ZONE_CLOSED_STATES
                    zone2_stopped = status.zone2_state in FF82_ZONE_CLOSED_STATES
                    if zone is None and zone1_stopped and zone2_stopped:
                        return
                    if zone == 1 and zone1_stopped:
                        return
                    if zone == 2 and zone2_stopped:
                        return
                    waiter = self.register_notification_waiter(NOTIFY_UUID)
                target = "both zones" if zone is None else f"Zone {zone}"
                raise TransactionTimeout(
                    f"STOP write completed but FF82 did not confirm {target} stopped."
                )
            finally:
                waiter.close()

    async def wait_for_ack(self, timeout: float = 5.0) -> bytes:
        try:
            await asyncio.wait_for(self._ack_event.wait(), timeout)
        except TimeoutError as exc:
            raise TransactionTimeout(
                "Timed out waiting for Hunter acknowledgement."
            ) from exc
        return self._last_ack or b""

    async def command(self, payload: bytes) -> None:
        if self._generation is not HunterGeneration.SECOND:
            raise TransactionError(
                "Generic FF83 command blocked for non-second-generation Hunter."
            )
        if len(payload) != 12:
            raise TransactionError(
                "Second-generation FF83 commands must be 12 bytes."
            )
        await self.write(FF83_UUID, payload, response=True)

    async def write_characteristic(
        self,
        uuid: str,
        payload: bytes,
    ) -> None:
        await self.write(uuid, payload)

    async def execute_sequence(
        self,
        *operations: Callable[[], Awaitable[None]],
    ) -> None:
        async with self.transaction():
            for operation in operations:
                await operation()

    async def _retry(
        self,
        func: Callable[[], Awaitable[None]],
        *,
        uuid: str | None = None,
        response: bool | None = None,
        payload_length: int | None = None,
    ) -> None:
        mode = (
            "with-response" if response is True
            else "without-response" if response is False
            else "auto"
        )
        try:
            await func()
        except BleakError as err:
            handle_getter = getattr(
                self._connection.client,
                "characteristic_handle",
                None,
            )
            handle = (
                handle_getter(uuid)
                if uuid is not None and callable(handle_getter)
                else None
            )
            if _is_att_write_not_permitted(err):
                _LOGGER.error(
                    "Hunter BLE write rejected by controller: "
                    "uuid=%s handle=%s mode=%s payload_len=%s "
                    "ATT error=0x03 (Write Not Permitted); not retrying: %s",
                    uuid,
                    handle,
                    mode,
                    payload_length,
                    err,
                )
                raise TransactionWriteNotPermitted(
                    f"Controller rejected write to {uuid} "
                    "(ATT 0x03 Write Not Permitted); retry suppressed."
                ) from err

            _LOGGER.warning(
                "BLE transaction failed uuid=%s handle=%s mode=%s "
                "payload_len=%s; invalidating session instead of retrying "
                "a possibly-delivered write: %s",
                uuid,
                handle,
                mode,
                payload_length,
                err,
            )
            self._notify_transport_error(err)
            raise TransactionError(
                f"BLE transaction failed for {uuid}; session invalidated."
            ) from err
