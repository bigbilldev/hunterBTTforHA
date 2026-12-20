"""Structured diagnostics for the GATT database exposed by a BLE backend.

This reports Bleak's parsed backend view. It is not a raw ESPHome protobuf
capture; proxy-side logs are still required to distinguish ESP-IDF discovery
from ESPHome service-response serialization.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from ..protocol.uuids import CLIENT_ID_UUID, COMMAND_UUID, SECOND_SERVICE_UUID

_LOGGER = logging.getLogger(__name__)

_TARGET_UUIDS = (COMMAND_UUID, CLIENT_ID_UUID)


def _normalise_uuid(value: Any) -> str:
    return str(value or "").strip().lower()


def _handle(value: Any) -> str:
    return f"0x{value:04X}" if isinstance(value, int) else "unknown"


def build_gatt_inventory(services: Iterable[Any]) -> list[str]:
    """Return stable, human-readable records for services, chars and descriptors."""
    records: list[str] = []
    for service in services or ():
        service_uuid = _normalise_uuid(getattr(service, "uuid", None))
        service_handle = getattr(service, "handle", None)
        service_end = getattr(service, "end_handle", None)
        records.append(
            f"service uuid={service_uuid} handle={_handle(service_handle)} "
            f"end_handle={_handle(service_end)}"
        )
        for characteristic in getattr(service, "characteristics", ()) or ():
            char_uuid = _normalise_uuid(getattr(characteristic, "uuid", None))
            char_handle = getattr(characteristic, "handle", None)
            properties = sorted(
                str(prop).strip().lower()
                for prop in (getattr(characteristic, "properties", ()) or ())
            )
            records.append(
                f"characteristic uuid={char_uuid} handle={_handle(char_handle)} "
                f"properties={','.join(properties) or 'none'}"
            )
            for descriptor in getattr(characteristic, "descriptors", ()) or ():
                records.append(
                    f"descriptor uuid={_normalise_uuid(getattr(descriptor, 'uuid', None))} "
                    f"handle={_handle(getattr(descriptor, 'handle', None))} "
                    f"owner_uuid={char_uuid} owner_handle={_handle(char_handle)}"
                )

    return records


def log_backend_gatt_inventory(
    services: Iterable[Any],
    backend: Any,
    *,
    stage: str,
) -> None:
    """Log the complete parsed backend GATT view at a discovery boundary."""
    service_list = list(services or ())
    characteristics = [
        characteristic
        for service in service_list
        for characteristic in (getattr(service, "characteristics", ()) or ())
    ]
    by_uuid = {
        _normalise_uuid(getattr(characteristic, "uuid", None)): characteristic
        for characteristic in characteristics
    }
    device_info = getattr(backend, "_device_info", None)
    proxy_version = getattr(device_info, "esphome_version", None)
    feature_flags = getattr(backend, "_feature_flags", None)

    _LOGGER.info(
        "Hunter proxy GATT discovery inventory: stage=%s backend=%s "
        "proxy_esphome_version=%s feature_flags=%s service_count=%d "
        "native_characteristic_count=%d",
        stage,
        type(backend).__name__ if backend is not None else "unknown",
        proxy_version if proxy_version is not None else "unknown",
        feature_flags if feature_flags is not None else "unknown",
        len(service_list),
        len(characteristics),
    )
    for target in (COMMAND_UUID, CLIENT_ID_UUID):
        characteristic = by_uuid.get(_normalise_uuid(target))
        _LOGGER.info(
            "Hunter proxy GATT target: stage=%s uuid=%s present=%s handle=%s "
            "properties=%s",
            stage,
            _normalise_uuid(target),
            characteristic is not None,
            _handle(getattr(characteristic, "handle", None)),
            sorted(
                str(prop).strip().lower()
                for prop in (getattr(characteristic, "properties", ()) or ())
            ) if characteristic is not None else [],
        )
    for record in build_gatt_inventory(service_list):
        _LOGGER.info("Hunter proxy GATT attribute: stage=%s %s", stage, record)
