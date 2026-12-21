# Hunter FFA5: three-layer GATT capture

**Purpose:** identify the first boundary at which the Hunter BTT GATT hierarchy changes. This is a read-only diagnostic. It must not alter GATT discovery, cache behavior, UUID mapping, notification registration, or watering commands.

## Known reference

The Android 6.1.49 capture identifies the following attributes in the Hunter service:

| ATT handle | Expected meaning | UUID / value |
|---|---|---|
| `0x005E` | FFA1 characteristic value | FFA1 |
| `0x005F` | FFA1 descriptor or following attribute | Verify against Android capture |
| `0x0060` | FFA1-related attribute | FF9F in the current capture |
| `0x0061` | Characteristic declaration | `0x2803` |
| `0x0062` | Characteristic value | FFA4 |
| `0x0063` | FFA5 characteristic declaration | `0x2803`, properties Read + Notify, value handle `0x0064`, UUID FFA5 |
| `0x0064` | FFA5 characteristic value | FFA5; six-byte client ID |
| `0x0065` | FFA5 CCCD | `0x2902` |

Use the Android btsnoop file as the authoritative source for the exact declaration bytes and neighboring attributes. Do not infer attribute types from UUID grouping in the HA log.

## Layer A — controller discovery (Android reference)

1. Use Android app 6.1.49 and capture a fresh connection with Bluetooth HCI snoop logging enabled.
2. Export the btsnoop/HCI log.
3. In Wireshark, isolate ATT traffic for the Hunter controller and locate primary-service, characteristic, and descriptor discovery.
4. Record the attribute handles, UUIDs, characteristic properties, declaration value bytes, and CCCD handle for `0x005E–0x0065`.
5. Preserve the unmodified capture and note controller model, firmware, Android/app version, and capture time.

This is the controller's over-the-air reference. Android and ESPHome are separate central connections; they cannot share one physical GATT session.

## Layer B — ESPHome proxy discovery and API serialization

Instrument a diagnostic build of the Olimex ESPHome proxy (currently ESPHome 2026.12.1). Keep the normal firmware configuration and cache policy unchanged.

### B1. Log the ESP-IDF discovered attribute database

In the ESP32 Bluedroid GATT-client discovery completion path, immediately after the remote database has been populated and before ESPHome converts it into its internal service/characteristic model, emit one structured record per attribute for handles `0x005E–0x0065`.

Find the callback by tracing the `ESP_GATTC_SEARCH_CMPL_EVT` / service-discovery completion handling and the `esp_ble_gattc_get_db` database retrieval path in the ESPHome `bluetooth_connection` ESP32 implementation. Do not add a second discovery operation.

Each record must include:
- connection ID and remote address (mask the address in any public issue);
- ATT handle and ESP-IDF database element type (service, characteristic, descriptor, included service);
- UUID in canonical form;
- for characteristic elements: properties and declaration/value handles when available;
- containing service start/end handles;
- discovery source/cache state if exposed by ESP-IDF.

The critical observation is whether the ESP-IDF database itself contains a characteristic declaration at `0x0063`, FFA5 value at `0x0064`, and CCCD at `0x0065`.

### B2. Log the exact ESPHome API response before transmission

In `esphome/components/bluetooth_connection/`, instrument `BluetoothConnection::process_pending_services()` at the point where each `api::BluetoothGATTGetServicesResponse` batch has been populated and immediately before it is sent.

The proxy's service-stream entry point is `BluetoothProxy::bluetooth_gatt_send_services()`; its main loop calls `process_pending_services()`. The shared batching helper is in `bluetooth_connection.cpp`. Log the final response object, not just the source database.

For the service containing handles `0x005E–0x0065`, log:
- service UUID and start/end handles;
- each serialized characteristic UUID, value handle, and properties;
- each serialized descriptor UUID and handle;
- batch index, number of services/characteristics/descriptors, and whether this is the final batch.

Also emit the encoded protobuf payload length and a hex dump only if the API layer exposes the encoded frame safely. The decoded response object is mandatory; a generic message dump that truncates before FFA5 is insufficient.

**Do not log unrelated devices or the full GATT database at INFO.** Gate detailed records behind a temporary compile-time diagnostic define or DEBUG/VERY_VERBOSE logging. Limit output to the target connection and handle range.

## Layer C — Home Assistant parsed result

Use the existing integration diagnostic in `hunter_btt/bluetooth/gatt_diagnostics.py`. It logs the parsed Bleak service/characteristic/descriptor hierarchy before FFA5 recovery, including handles, properties, and descriptor ownership.

1. Enable DEBUG for `custom_components.hunter_btt.bluetooth.gatt_diagnostics` and the ESPHome Bluetooth integration as needed.
2. Clear the proxy's GATT cache once, then make one HA connection to the same controller.
3. Preserve the complete HA log from connection through service discovery and the FFA5 subscription attempt.
4. Do not use the recovered FFA5 object as the Layer C comparison; compare the **native** parsed inventory before recovery.

## Single-session correlation and result matrix

Layers B1 and B2 must be captured during the **same ESPHome-to-controller connection**. Layer C is the Home Assistant parse of that exact API response. Layer A is the independent Android reference capture.

| First mismatch | Conclusion |
|---|---|
| Android A differs from ESP-IDF B1 | Controller behavior, cache/source discrepancy, or Android reference needs revalidation |
| B1 is correct; ESPHome API object B2 is wrong | ESPHome database-to-API serialization defect |
| B2 is correct; HA native inventory C is wrong | Home Assistant ESPHomeClient/Bleak parsing defect |
| A, B1, B2, C all agree | Hierarchy is not the cause; investigate FFA5 notify registration/CCCD handling separately |

A missing attribute in a text log is not proof of omission unless the complete decoded response object is captured. Likewise, an ESPHome log saying a notify request was handled is not proof that the controller delivered notifications.

## Required capture bundle

Attach these files together, with timestamps synchronized as closely as practical:

1. Android btsnoop/HCI capture (Layer A).
2. ESPHome diagnostic log containing B1 raw database records and B2 decoded API response records.
3. Complete Home Assistant log containing Layer C native inventory.
4. Proxy YAML and exact ESPHome firmware version/build identifier.
5. Controller model and firmware version.

Redact Wi-Fi credentials, API encryption keys, passwords, and device addresses before sharing.

## Safety and regression boundary

This diagnostic must remain observational:
- no changes to characteristic discovery or serialization behavior;
- no UUID aliasing or remapping;
- no raw GATT writes or manual CCCD writes;
- no changes to cache settings or discovery retries;
- no changes to FF81/FF82/FF83 packet handling or watering behavior.

The existing HA-side FFA5 reconstruction remains in place for this diagnostic. FF83 writes and FF82 start/stop confirmation are known-good and must not be modified as part of this investigation.
