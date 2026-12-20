# Three-layer Hunter GATT discovery capture

## Goal

Locate where the Hunter controller's GATT attribute hierarchy changes:

1. Android's direct ATT discovery view.
2. The ESP32/ESPHome proxy's discovered GATT table and the service table it sends to Home Assistant.
3. Home Assistant's decoded ESPHome API response and final Bleak service collection.

The specific symptom is that the attributes following FFA1 (starting around handle 0x005F) appear as descriptors owned by FFA1, including characteristic-declaration UUID 0x2803 entries, the FF9F/FFA4/FFA5 values, and the FFA5 CCCD. The integration's existing inventory captures layer 3; this procedure adds the missing proxy-side evidence and preserves the API-to-Bleak boundary.

## Important: correlate sessions honestly

An Android btsnoop capture made by the phone and a connection made through the ESPHome proxy are separate central connections; they cannot be the same simultaneous BLE connection. Capture Android and proxy sessions sequentially against the same physical Hunter controller, without changing controller firmware or state. Record UTC timestamps, controller identity, proxy identity, and firmware/build versions for each run. The proxy-side raw table, proxy service response, and HA inventory **must** come from the same proxy connection.

## Current evidence and a testable ESP-IDF capacity hypothesis

ESPHome's current ESP32 BLE documentation describes `esp32_ble.max_discovered_characteristics` as the number of discovery entries available for services plus characteristics. It documents a default of 50 and explicitly says entries beyond the limit can be dropped and appear as descriptors of the last retained characteristic, with notifications failing for those dropped characteristics. The option controls ESP-IDF's `CONFIG_BT_GATTC_MAX_CACHE_CHAR`; the documented range is 1–500 and discovery-time memory is approximately 28 bytes per entry.

That documented failure mode closely resembles the FFA1 ownership pattern. It is **not yet proven** to be the cause here: the existing inventory's aggregate characteristic count is not, by itself, enough to establish the number of entries required by the largest service or the actual compiled ESP-IDF limit. Capture the configured/compiled value and any overflow warning.

### Controlled A/B test (do this before writing a custom ESPHome patch)

On the Olimex ESP32-POE-ISO proxy, record the current `esp32_ble:` configuration and build metadata. Then make a diagnostic-only build with:

```yaml
esp32_ble:
  max_discovered_characteristics: 100
```

Preserve all other settings and use the same ESPHome version/framework. Reflash, restart the proxy, and trigger one fresh Hunter connection. Do not change Home Assistant's cache/recovery code between A and B. Record whether the malformed FFA1 descriptor grouping disappears and whether FFA5 notification registration succeeds.

A value of 100 is a diagnostic margin, not a proposed permanent default. The option uses discovery-time memory; revert the override after the test unless the result demonstrates it is needed and the proxy remains stable.

## Layer 1 — Hunter controller: Android btsnoop ATT discovery

Capture a fresh Android connection to the same controller and export the btsnoop/HCI log. Preserve the unfiltered original file.

The decoded report must include:

- Primary service discovery (ATT Read By Group Type) and service start/end handles.
- Characteristic declaration discovery (ATT Read By Type for UUID 0x2803).
- Every declaration's handle and raw five-byte value: properties, value handle, and UUID.
- Attribute/descriptor discovery (ATT Find Information), including CCCD handles.
- The full region around handles 0x005E–0x0066, not just FFA5.
- Any repeated discovery, cache refresh, or error exchanges.

For FFA5, retain the known reference tuple if reproduced: declaration handle 0x0063 with bytes `12 64 00 A5 FF`, value handle 0x0064, and CCCD 0x0065. Do not assume the adjacent FF9F/FFA4 declarations until this new capture confirms them.

Deliverables: original btsnoop file, decoded ATT transcript, Android model/OS/app version, controller identifier, and capture timestamp.

## Layer 2 — ESPHome proxy: discovery table before API serialization

The decisive proxy evidence must be collected **inside the ESPHome firmware**, before the GATT table is streamed to the API client. Ordinary Home Assistant logs cannot prove what ESP-IDF returned before ESPHome constructs the response.

For the same proxy connection, log or temporarily instrument two boundaries:

### 2A. ESP-IDF discovery result / ESPHome in-memory GATT table

Immediately after ESP-IDF discovery completes and ESPHome has materialized the peer's GATT table, emit a structured, read-only dump containing:

- Connection address/connection index and discovery completion status.
- ESPHome version, ESP-IDF version, framework, and effective `CONFIG_BT_GATTC_MAX_CACHE_CHAR` value.
- Configured `max_discovered_characteristics` value.
- Service UUID and start/end handles.
- For each characteristic: declaration handle, value handle, UUID, and properties.
- For each descriptor: handle, UUID, and owning characteristic.
- Total service, characteristic, and descriptor counts.
- Any ESP-IDF discovery/cache overflow or truncation status, especially messages indicating characteristics after a particular handle were dropped.

The critical check is whether handles 0x005F–0x0065 are already attached to FFA1 in this in-memory table, or whether they are represented as separate characteristics before serialization.

### 2B. Service response immediately before it is sent to Home Assistant

At the Bluetooth proxy's GATT service streaming/serialization boundary, dump the exact logical records being emitted (not just the source table). Include the same service/characteristic/descriptor fields and connection correlation data.

If 2A is correct but 2B is malformed, the defect is in ESPHome's table-to-API response construction/streaming. If both are malformed, investigate the ESP-IDF discovery result, cache capacity, or ESPHome's table materialization. If 2B is correct but HA's decoded response is malformed, investigate the API transport/decoding boundary.

Use debug-level logging or a temporary diagnostic patch; do not add raw ATT writes, manual CCCD writes, or changes to connection behavior. Keep the patch observational and remove it after collection.

## Home Assistant — capture both sides of the API/Bleak boundary

The integration's existing `Hunter proxy GATT discovery inventory` records are still required. Preserve the full log from connect through service discovery and notification registration.

Also enable the relevant `bleak_esphome` / `aioesphomeapi` debug output that contains the decoded `Got services: ESPHomeBluetoothGATTServices(...)` response. This record is particularly valuable because it represents the decoded proxy response before conversion into Bleak's service collection.

For the same proxy connection, retain:

- Decoded `ESPHomeBluetoothGATTServices` response from `bleak_esphome`.
- Existing `Hunter proxy GATT discovery inventory` records from the native Bleak service collection.
- Proxy ESPHome version, feature flags, connection address, initial/uncached stage, and timestamps.
- FFA5 read/recovery result and notification registration result (including handle and GATT status).
- FF83/FF82/FF8A operational regression logs, if the normal 10-second Zone 1 test is run.

Do not clear caches repeatedly as a workaround. For the A/B test, perform one controlled fresh connection after each proxy firmware build and label the logs A or B.

## Interpretation matrix

| Android ATT | ESPHome in-memory table (2A) | Proxy response (2B) | HA decoded API response | HA Bleak inventory | Interpretation |
|---|---|---|---|---|---|
| Correct | Malformed | Malformed | Malformed | Malformed | ESP-IDF discovery/cache capacity or ESPHome table materialization |
| Correct | Correct | Malformed | Malformed | Malformed | ESPHome service response construction/serialization |
| Correct | Correct | Correct | Malformed | Malformed | API transport/decoding or response reconstruction before Bleak |
| Correct | Correct | Correct | Correct | Malformed | Bleak ESPHome-to-Bleak conversion |
| Correct | Correct with limit 100; malformed at baseline | Correct with limit 100 | Correct with limit 100 | Correct with limit 100 | Strong evidence that the discovery-entry limit caused truncation |

If Android itself shows the same hierarchy, revisit the controller's GATT database or the Android capture interpretation before attributing the problem to ESPHome.

## Safety and regression

- Keep the existing FFA5 declaration-based read recovery and best-effort notification behavior unchanged during diagnosis.
- Do not manually write CCCDs or raw handles.
- Do not remap FF83 to FFA0/FFA1.
- After each diagnostic build, verify normal connection and the established 10-second Zone 1 start/stop sequence with FF82 confirmation.
- Treat any proxy stability or memory regression from the higher discovery limit as a diagnostic result; do not leave the higher value enabled without evaluating it.

## References

- ESPHome ESP32 BLE configuration: https://esphome.io/components/esp32_ble/
- ESPHome BLE GATT architecture: https://developers.esphome.io/architecture/components/bluetooth/
- Existing investigation: https://github.com/esphome/esphome/issues/23471
- Earlier Home Assistant parsed-inventory PR: https://github.com/bigbilldev/hunterBTTforHA/pull/65
