# FFA5 GATT cache diagnostic runbook

## Purpose

This diagnostic distinguishes a stale bleak-esphome host service-cache entry
from a service-table classification that is reproduced by a fresh ESPHome
proxy discovery. It is opt-in and does not change normal connection setup or
watering behavior.

## How to run it

1. Update the integration to this diagnostic branch.
2. Make sure the Hunter controller is idle. Do not run this while a watering
   cycle is active.
3. In Home Assistant, open the Hunter BTT device and press the diagnostic
   button **Clear Bluetooth GATT Caches**.
4. Allow the integration to disconnect and reconnect once. The normal
   initialization sequence then runs again, including a new FFA5 live read,
   FF81 initialization, and an FFA5 notification-subscription attempt.
5. Save the Home Assistant log covering the button press through the end of
   initialization.

The button is deliberately separate from normal startup. It refuses to run
when the integration is disconnected, the controller is not second-generation,
or the integration reports an active watering run. Before clearing either
cache, it also reads live FF82 status and requires both zones to report the
captured stopped-state value `0x01`. If FF82 cannot be read or either zone
reports another state, the diagnostic aborts without disconnecting. This live
check protects against watering started locally at the controller, which may
not be reflected in Home Assistant's local state.

## What is cleared

The integration calls the supported bleak-esphome `clear_cache()` extension
exactly once while the BLE connection is active. In the supported backend,
that method:

- clears the host-side GATT service LRU cache;
- clears the host-side cached MTU; and
- when the proxy advertises the `CACHE_CLEARING` feature, calls the
  ESPHome API method `bluetooth_device_clear_cache(address)`, which requests
  the proxy's device-specific ESP-IDF GATT cache clear.

The integration checks for the `CACHE_CLEARING` feature before starting. If
the proxy does not advertise it, the diagnostic aborts rather than silently
performing only a host-side clear. It does not call
`bluetooth_device_clear_cache` a second time: bleak-esphome's supported
`clear_cache()` implementation already performs that API operation, so a
second call would clear the same proxy cache twice.

A successful clear is followed by one disconnect/reconnect. No automatic
cache clear is added to ordinary initialization or reconnect paths.

## Cache-source instrumentation

During connection setup, the integration temporarily captures the
bleak-esphome backend's own service-cache DEBUG record for this device and
re-emits it at INFO:

- `service_cache_source=host_lru_cache_hit`: the backend reused the host
  LRU service collection.
- `service_cache_source=proxy_fresh_gatt_discovery`: the host cache missed
  and the backend requested the service inventory from the ESPHome proxy.
- `service_cache_source=not_reported`: this backend version did not emit
  the expected cache-source record; do not infer a cache hit or miss.

The temporary logger-level change is restored immediately after connection
setup.

## GATT inventory captured

The integration logs the backend's native Bleak service collection, before
the integration's declaration-based FFA5 reconstruction, including:

- total native characteristic count;
- any characteristic at value handle `0x0064`;
- the attribute at handle `0x0063` (expected characteristic declaration);
- the attribute at handle `0x0064` (expected FFA5 value);
- the attribute at handle `0x0065` (expected CCCD); and
- the parent characteristic UUID and handle for descriptor entries.

This is separate from the integration inventory, which may include the
reconstructed FFA5 characteristic. Compare the native view with the Android
layout: declaration `0x0063`, FFA5 value `0x0064`, CCCD `0x0065`, with
the FFA1 parent relationship recorded if the proxy still classifies these
attributes as descriptors.

## Expected log sequence

Look for these entries:

1. `Hunter ESPHome GATT service source=...`
2. `Hunter ESPHome native GATT view: ...`
3. `Hunter explicit GATT cache clear completed: ...`
4. A new service-source and native-inventory pair after reconnect.
5. `Hunter FFA5 notify path: ...`
6. Either successful FFA5 notification subscription or
   `Hunter FFA5 notify activation failed: ...`
7. `Hunter FF81 initialization packet written using FFA5 client ID`
8. `Hunter second-generation initialization completed`

The FFA5 notification registration is retried automatically by the normal
second-generation subscription sequence after reconnect. The diagnostic
records the result; it does not make notification success a prerequisite.

## Interpreting the result

- **Before clear: host LRU hit; after clear: proxy fresh discovery; FFA5 is
  now a native characteristic and notify succeeds.** This supports a stale
  host-side service-cache entry as the cause.
- **After clear: proxy fresh discovery; FFA5 is still represented as a
  descriptor under FFA1; notify still fails at handle `0x0064`.** This
  strongly shifts the investigation to ESPHome/ESP-IDF proxy discovery or
  its device-side GATT cache, rather than the stale host LRU.
- **After clear: proxy fresh discovery; FFA5 is now a native characteristic,
  but notify still fails at handle `0x0064`.** The service-table
  classification is no longer the explanation; investigate proxy
  notification registration for that characteristic.
- **After clear: FFA5 is a native characteristic and registration fails at
  CCCD handle `0x0065`.** Investigate the descriptor/CCCD stage instead.
- **Cache source is not reported.** Retain the native inventory and enable
  `bleak_esphome.backend.client: debug` in Home Assistant logging for a
  follow-up capture; do not guess the source.

## Safety and unchanged behavior

- FFA5 remains a live-read input to FF81 initialization.
- FFA5 notification failure remains nonfatal.
- FF82 and FF8A subscriptions remain in the normal subscription sequence.
- No FF81, FF82, FF83, FF84, START, or STOP payloads are changed.
- No watering command is issued by the diagnostic button.
- The controller is disconnected/reconnected, so only run this diagnostic
  while idle.
