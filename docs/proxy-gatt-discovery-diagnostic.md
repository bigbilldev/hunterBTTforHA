# Proxy-side GATT discovery inventory

## Objective

Determine where the Hunter GATT database diverges between Android's native
ATT discovery and the database delivered through the ESPHome Bluetooth proxy
and parsed by Home Assistant's Bleak ESPHome backend.

This PR adds an expanded, read-only inventory at the Home Assistant boundary.
It does not change discovery, cache handling, characteristic lookup, writes,
notification registration, or watering behavior.

## What the integration can observe

At each new connection's initial service-discovery boundary (and on the
existing uncached rediscovery path), the integration logs:

- Bleak backend class, ESPHome proxy firmware version and backend feature flags;
- service count and native characteristic count;
- native FF83 and FFA5 presence, value handles and reported properties;
- every parsed service UUID, start handle and end handle;
- every parsed characteristic UUID, value handle and properties;
- every descriptor UUID and handle, including the parent characteristic UUID
  and handle to which Bleak assigned it.

The key records are prefixed:

- `Hunter proxy GATT discovery inventory`
- `Hunter proxy GATT target`
- `Hunter proxy GATT attribute`

The output is deliberately taken from `active_client.services` before
declaration-based FFA5 reconstruction. It therefore describes the backend's
native parsed service collection, not the integration's recovered FFA5 object.

## How this addresses the earlier FF83 contradiction

The older architecture note recorded FF86 resolving while FF83 lookup returned
`None`, and suggested testing whether FFA0 or FFA1 was a remapped command
characteristic. That was a useful hypothesis for that earlier session, but
it is not established by the later successful watering baseline: FF83 writes
were subsequently observed to start and stop Zone 1, with FF82 state
confirmation.

This diagnostic explicitly reports FF83 presence and properties on each
connection. Do not remap FF83 to FFA0/FFA1 based solely on an incomplete or
historical inventory. The Android UUID mapping remains the protocol reference
unless a fresh capture proves otherwise.

## What this does not capture

This is a parsed backend inventory, not the raw ESPHome API protobuf service
response or the ESP-IDF GATT discovery result. If the inventory is malformed,
the next comparison requires ESPHome proxy logs from the same connection,
ideally with Bluetooth/GATT discovery debug logging enabled, plus an Android
btsnoop capture from the same controller.

The resulting evidence can separate these possibilities:

1. ESP-IDF's discovered ATT table is already incomplete or misclassified;
2. ESPHome's service-table serialization emits incorrect UUID/handle/ownership
   data;
3. Home Assistant's ESPHome backend parses a correct proxy response into an
   incorrect Bleak service collection;
4. a stale cache differs from a fresh discovery.

A single Bleak inventory cannot distinguish 1–3 by itself.

## Hardware collection procedure

1. Install this diagnostic branch and restart Home Assistant.
2. Trigger a fresh Hunter connection. Preserve the complete log from connection
   establishment through the inventory records.
3. Record the ESPHome proxy version and enable ESPHome Bluetooth/GATT debug
   logging for the same connection if available.
4. Collect the Hunter Android btsnoop service-discovery capture, including
   service boundaries and characteristic declaration/value/descriptor handles.
5. Repeat once with the existing uncached rediscovery path if it is naturally
   triggered; do not force repeated cache clearing as a routine workaround.
6. Keep the existing successful 10-second Zone 1 start/stop test as the
   regression check. No packet or watering changes are part of this PR.

## Expected interpretation

- FF83 absent from the native inventory: investigate the proxy discovery /
  service serialization path before changing command UUIDs.
- FF83 present with writable properties: the old missing-FF83 observation is
  not reproduced; compare handles/properties and the exact connection/session.
- FFA5 represented as descriptors under FFA1: confirms the current malformed
  Bleak backend view; use the declaration and adjacent handle records to
  compare with proxy-side logs.
- Android and proxy ATT handles agree, but Bleak differs: focus on the
  Home Assistant ESPHome backend parser.
- Android and proxy logs already differ: focus below Home Assistant, in
  ESPHome / ESP-IDF discovery and service-table construction.

## Safety

The diagnostic is observational only. It does not try FFA0/FFA1 as command
aliases, does not write raw handles, does not manually write CCCDs, and does
not alter the existing best-effort FFA5 subscription behavior.
