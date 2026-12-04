"""
Notification decoding for the Hunter BTT BLE protocol.

The Android 6.1.49 native Second_8A_Protocol and Second_8F_Protocol
classes parse the same 16-byte structure. The characteristic identifies
the zone: FF8A is Zone 1 and FF8F is Zone 2. There is no zone byte in
this payload.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class NotificationType(IntEnum):
    UNKNOWN = 0
    STARTED = 1
    STOPPED = 2
    PAUSED = 3
    FINISHED = 4
    ERROR = 5


@dataclass(slots=True)
class RuntimeNotification:
    running: bool
    zone: int
    remaining_seconds: int
    mode_type: int
    raw: bytes


@dataclass(slots=True)
class CommandNotification:
    success: bool
    notification: NotificationType
    raw: bytes


@dataclass(slots=True)
class StatusNotification:
    zone: int
    running: bool
    manual: bool
    timer_enabled: bool
    cycling_enabled: bool
    battery_percent: int | None = None
    raw: bytes | None = None


# Android Second_8A_Protocol.a()/parse() and Second_8F_Protocol.a()/parse()
# serialize the type first, followed by timer, cycling run, cycling soak,
# manual run, and external-manual time fields.
_COUNTDOWN_FIELDS = {
    1: (1, 2, 3),     # timer: tmRunHour/Minute/Second
    2: (4, 5, 6),     # cycling run: cmRunHour/Minute/Second
    4: (7, 8, 9),     # cycling soak: cmSoakHour/Minute/Second
    8: (10, 11, 12),  # manual run: mRunHour/Minute/Second
    16: (13, 14, 15), # external manual: emHour/Minute/Second
}
_NON_RUNTIME_TYPES = frozenset((0, 6))  # idle/default and stop/reset records


def _decode_hms(payload: bytes, offsets: tuple[int, int, int]) -> int:
    hours, minutes, seconds = (payload[index] for index in offsets)
    if minutes > 59 or seconds > 59:
        raise ValueError(
            "Invalid Hunter countdown HMS fields: "
            f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        )
    return hours * 3600 + minutes * 60 + seconds


def decode_countdown(payload: bytes, *, zone: int = 1) -> RuntimeNotification:
    """
    Decode a zone-specific FF8A/FF8F runtime notification.

    Native layout (both characteristics, 16 bytes):
      0     type
      1..3  tmRunHour/Minute/Second
      4..6  cmRunHour/Minute/Second
      7..9  cmSoakHour/Minute/Second
      10..12 mRunHour/Minute/Second
      13..15 emHour/Minute/Second

    The BLE characteristic determines the zone.
    """
    if zone not in (1, 2):
        raise ValueError(f"Invalid Hunter countdown zone: {zone}")
    if len(payload) != 16:
        raise ValueError(
            f"Hunter FF8A/FF8F payload must be exactly 16 bytes; got {len(payload)}"
        )

    mode_type = payload[0]
    if mode_type in _NON_RUNTIME_TYPES:
        # These records are valid protocol events but carry no active runtime.
        remaining = 0
    else:
        offsets = _COUNTDOWN_FIELDS.get(mode_type)
        if offsets is None:
            raise ValueError(f"Unknown Hunter countdown type: {mode_type}")
        remaining = _decode_hms(payload, offsets)

    return RuntimeNotification(
        running=remaining > 0,
        zone=zone,
        remaining_seconds=remaining,
        mode_type=mode_type,
        raw=bytes(payload),
    )


def decode_command_notification(payload: bytes) -> CommandNotification:
    """Decode an FF82 command/status notification."""
    if not payload:
        raise ValueError("Empty payload")

    success = payload[0] == 0x00
    notification = NotificationType.UNKNOWN
    if len(payload) > 1:
        notification = {
            0x01: NotificationType.STARTED,
            0x02: NotificationType.STOPPED,
            0x03: NotificationType.PAUSED,
            0x04: NotificationType.FINISHED,
            0x05: NotificationType.ERROR,
        }.get(payload[1], NotificationType.UNKNOWN)

    return CommandNotification(success, notification, bytes(payload))


def decode_status_notification(payload: bytes) -> StatusNotification:
    """
    Legacy decoder retained for import compatibility.

    FF8F is not a generic status characteristic on the BTT201: it is
    Zone 2's Second_8F runtime notification. New code must call
    decode_countdown(payload, zone=2) for FF8F.
    """
    if len(payload) < 8:
        raise ValueError("Invalid legacy status payload")
    flags = payload[0]
    battery = payload[2] if len(payload) > 2 and payload[2] <= 100 else None
    return StatusNotification(
        zone=payload[1],
        running=bool(flags & 0x01),
        manual=bool(flags & 0x02),
        timer_enabled=bool(flags & 0x04),
        cycling_enabled=bool(flags & 0x08),
        battery_percent=battery,
        raw=bytes(payload),
    )


def decode_notification(characteristic_uuid: str, payload: bytes):
    """Decode a notification using its characteristic-specific zone."""
    uuid = characteristic_uuid.lower()
    if uuid.endswith("ff8a-0000-1000-8000-00805f9b34fb"):
        return decode_countdown(payload, zone=1)
    if uuid.endswith("ff8f-0000-1000-8000-00805f9b34fb"):
        return decode_countdown(payload, zone=2)
    if uuid.endswith("ff82-0000-1000-8000-00805f9b34fb"):
        return decode_command_notification(payload)
    return payload
