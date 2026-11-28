# FFA5 notification subscription diagnostics

The 16-bit FFA5 declaration parser is retained unchanged. It reconstructs a
Bleak characteristic with:

- value handle `0x0064`;
- properties `read` and `notify`;
- Client Characteristic Configuration Descriptor (UUID `0x2902`) at
  handle `0x0065`.

The recovered object is held in `HunterBLEClient._recovered_characteristics`
and returned by `characteristic_object()`. The original Bleak service
collection remains unchanged: its handle `0x0064` and CCCD `0x0065` remain
represented as descriptors under the preceding FFA1 characteristic. The
recovery code passes the exact reconstructed FFA5 characteristic object to
`BleakClient.start_notify()`, with a new Bleak descriptor object for CCCD
`0x0065` attached to it.

## ESPHome backend behavior

The ESPHome Bleak backend first calls the proxy's
`bluetooth_gatt_start_notify(address, characteristic.handle, ...)`. If the
proxy advertises the `REMOTE_CACHING` feature, the backend then obtains the
CCCD using `characteristic.get_descriptor(CCCD_UUID)` and explicitly writes
that descriptor's handle with `01 00` (notify enable). For FFA5, that should be
handle `0x0065`. Without `REMOTE_CACHING`, the backend returns after the
proxy subscription call and does not issue that separate host-side descriptor
write.

This order is diagnostically important: an error reported against
characteristic handle `0x0064` is from the initial proxy
`bluetooth_gatt_start_notify` operation; an error from the explicit CCCD
write should identify descriptor handle `0x0065`.

Inspection of the pinned backend implementation shows that
`ESPHomeClient.start_notify()` does not look the characteristic up in
`self.services`. It consumes the supplied characteristic object's handle
directly for proxy registration, then uses that same object's descriptor list
for the CCCD write. Thus the absence of FFA5 from the host-side service
collection is not, by itself, a reason for the backend to reject the object.

Bleak's service collection exposes add operations but no public remove or
re-parent operation. In this capture, the original descriptor entries at
handles `0x0064` and `0x0065` are already attached to FFA1. Adding a second
characteristic without moving those entries would leave duplicate/conflicting
attribute ownership; mutating Bleak's private collections would be brittle.
The integration therefore does not rewrite the backend's native collection.
The regression test now models a real `BleakGATTServiceCollection`, proves
that FFA5 remains absent there, and verifies that the exact recovered object
(with its own CCCD descriptor) is passed to the backend.

The ESPHome backend's host-side collection is also distinct from the proxy
firmware's native GATT client table. Reconstructing a Bleak object cannot add
a characteristic to the ESP32's internal GATT cache.

In ESPHome 2026.11.0, the ESP32 Bluedroid service streamer counts entries of
type `ESP_GATT_DB_CHARACTERISTIC` and enumerates them with
`esp_ble_gattc_get_all_char()`. It then enumerates descriptors separately
with `ESP_GATT_DB_DESCRIPTOR` and `esp_ble_gattc_get_all_descr()`, grouped
under each characteristic. The 45-characteristic host view is therefore built from the ESPHome service
response; it is not an independent re-interpretation of Android's database.
There are two possible sources for that response. With `REMOTE_CACHING`
enabled, `bleak-esphome` can reuse its host-side LRU service collection; on a
cache miss it requests the service table from the proxy. The existing
diagnostic does not tell us whether this particular 45-characteristic view
was a host-cache hit or a fresh proxy response.

When the declaration at `0x0063`, FFA5 value at `0x0064`, and CCCD at
`0x0065` appear as descriptors under FFA1, that classification is present in
the service collection used by the backend. If the view came from a fresh
proxy response, it reflects the ESP-IDF GATT database; if it came from the
host LRU, it may be an older copy of that proxy response. See the
[ESPHome 2026.11.0 Bluedroid service streamer](https://github.com/esphome/esphome/blob/2026.11.0/esphome/components/bluetooth_connection/bluetooth_connection_bluedroid.cpp).

The same ESPHome version implements Bluedroid notification registration by
calling `esp_ble_gattc_register_for_notify()` with the requested value
handle. It does not perform a UUID lookup in the host-side Bleak collection.
Thus error 135 on handle `0x0064` is consistent with the proxy's ESP-IDF
stack rejecting a handle that its GATT database does not expose as a
characteristic. The root cause of the ESP-IDF database classification is not
proven by the host log alone.

The `bleak-esphome` `clear_cache()` method clears its host-side LRU service
and MTU caches. ESPHome 2026.11.0 also advertises cache clearing for ESP32;
the proxy's `bluetooth_device_clear_cache` handler calls
`esp_ble_gattc_cache_clean(address)` to clear the on-device GATT cache. The
integration currently uses its cache-refresh/reconnect path only when
declaration recovery fails completely. Since FFA5 recovery currently
succeeds, that path is not exercised. The next useful hardware experiment is
to clear both caches once, reconnect, and compare whether the service response
now exposes FFA5 as a characteristic. This distinguishes a stale host LRU
entry from a persistent ESP-IDF discovery/cache classification. This PR does
not trigger that clear automatically, to avoid adding a reconnect to an
otherwise successful initialization path. See the
[ESPHome cache-clear implementation](https://github.com/esphome/esphome/blob/2026.11.0/esphome/components/bluetooth_connection/bluetooth_connection.cpp).

The new diagnostics log the UUID and parent owner for native descriptor
handles `0x0064` and `0x0065`, whether an actual FFA5 characteristic exists
at handle `0x0064`, and the total characteristic count. This should make the
proxy's native classification explicit on the next physical connection.

## Initialization remains independent

FFA5 notification subscription is best-effort. The client records the failure
and continues through the remaining subscription list. The manager then
performs the successful FFA5 live read and FF81 initialization sequence as
before. No initialization prerequisite or watering command packet was changed.

## Next hardware log to collect

After updating the integration, reconnect once and capture these log entries:

- `Hunter FFA5 notify path` — should report characteristic handle 100 and
  CCCD handle 101;
- the backend feature flags;
- `Hunter FFA5 notify activation failed`, if it still fails, including the
  actual failing ATT handle;
- `Hunter FF81 initialization packet written` and
  `Hunter second-generation initialization completed`.

If the feature flags show `REMOTE_CACHING` enabled and the failure is still
reported at handle 100, the proxy's initial notification-registration request
is failing before the explicit CCCD write. If the error moves to handle 101,
the failure is specifically in the descriptor write.


## FFA5 notification failure: current investigation

The 2026-11-28 connection log showed that FFA5 was recovered from its
declaration as value handle 0x0064 with a CCCD at 0x0065. Its live read and
the FF81 initialization write succeeded, but FFA5 notification activation
failed with ESPHome GATT error 135 (0x87), described as Illegal parameter.
Other notification subscriptions, including FF82 and FF8A, succeeded.

The distinction between the two notification stages matters. The ESPHome
Bleak backend implementation first sends the proxy notification-registration
request for the characteristic value handle. Only after that succeeds, and
when REMOTE_CACHING is enabled, it writes 01 00 to the CCCD descriptor handle.
See the upstream
[ESPHome Bleak start_notify implementation](https://github.com/Bluetooth-Devices/bleak-esphome/blob/b2fb6bf4cb2ea4bf52284ce8664d11e3de46fdf4/src/bleak_esphome/backend/client.py).

Consequently, the observed error naming handle 100 (0x0064) is evidence that
the first proxy registration stage failed. The backend did not reach the
subsequent CCCD write to handle 101 (0x0065). This is not evidence that the
CCCD payload 01 00 itself was rejected.

ESPHome's proxy forwards the registration request to its GATT connection's
notify-characteristic operation and reports any returned GATT error against
the characteristic handle. See
[ESPHome bluetooth_proxy.cpp](https://github.com/esphome/esphome/blob/dev/esphome/components/bluetooth_proxy/bluetooth_proxy.cpp).
The ESP-IDF GATT client API documents that notification-registration
validation can report ESP_GATT_ILLEGAL_PARAMETER when the characteristic
handle fails its service-cache validation; the documentation also notes that
validation may be skipped if the cache is not yet ready. See the
[ESP-IDF GATT client registration documentation](https://docs.espressif.com/projects/esp-idf/en/latest/esp32h21/api-reference/bluetooth/esp_gattc.html).

This makes a proxy-side GATT service/handle-cache mismatch a plausible
investigation target, not a confirmed root cause. The diagnostics record
whether the recovered FFA5 handle/UUID appears as a characteristic in the
Bleak service collection, the number of native-view characteristics, and
which characteristic owns descriptor handles 0x0064 and 0x0065. They also
retain the proxy ESPHome version, backend feature flags, and recovered
service/CCCD handles. The FFA5 subscription remains best-effort; successful
FFA5 reads, FF81 initialization, FF82/FF8A subscriptions, and watering
commands are not changed.

### Next evidence needed

On the next reconnect, retain the new Hunter FFA5 notify path and
Hunter FFA5 notify activation failed entries. If backend_service_match is
false, compare the proxy-returned service table with the recovered declaration
and Android's service table. Also collect ESPHome proxy logs around service
discovery and notification registration, including the proxy firmware version.

If backend_service_match is true but the proxy still returns error 135 at
handle 100, the next investigation should move below the Home Assistant
Bleak service collection: inspect the proxy's internal GATT client cache and
the result of its notify-characteristic registration call. Do not work around
this by writing handle 100 as if it were a CCCD, and do not make FFA5
notification failure fatal while the live FFA5 read/FF81 initialization path
continues to work.

## Follow-up PR #31 hardware capture: 2026-11-28 12:48

The latest log `Hunter Recent Log(20261128-204943).txt` confirms the
backend-side classification with the new diagnostics:

- Initial service discovery reports 45 characteristics and FFA5 missing.
- Declaration recovery reads declaration handle `0x0063` as
  `12 64 00 A5 FF`, reconstructs FFA5 at value handle `0x0064`, and finds
  CCCD `0x0065`. The integration view then reports 46 characteristics.
- The backend still reports 45 characteristics, no characteristic at handle
  100, and descriptor handle 100 with UUID FFA5 owned by FFA1 at handle 94.
- Descriptor handle 101 is UUID `0x2902`, also owned by FFA1 at handle 94.
- FFA5 notify registration fails at handle 100 with GATT error 135
  (Illegal parameter). This is the proxy registration stage, not the later
  CCCD write.
- FF82 and FF8A notification subscriptions both succeed, as do the other
  proprietary notification subscriptions.
- The FFA5 live-read/FF81 initialization sequence continues successfully:
  the log records the FF81 initialization packet written using the FFA5 client
  ID, followed by successful FF84 synchronization attempt and FF82/FF83 state
  synchronization. Initialization completes normally.

This capture confirms the integration-side recovery is working while the
backend service view still classifies handles 100 and 101 as descriptors under
FFA1. It does **not** identify whether the 45-characteristic backend view was
served from bleak-esphome's host LRU cache or freshly requested from the
ESPHome proxy; no host-cache hit/miss marker or explicit cache-clear event is
present in the log. It therefore does not yet prove whether the stale
classification originates in the host LRU or the proxy/ESP-IDF GATT cache.

The only FF83 write in this capture is the initialization state-sync write
(`command=OTHER`, `write_id=1`, one attempt). There are no START_ARM or STOP
writes, and no watering-run FF82/FF8A state transitions in this log. This
capture is therefore evidence for the FFA5 backend investigation, not a new
manual watering or STOP test.
