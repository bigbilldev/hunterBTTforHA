# FFA5 backend GATT inventory diagnostic

## Purpose

Investigate why FFA5 notification registration continues to fail with ESPHome GATT error 135 at value handle `0x0064`, while declaration-based FFA5 recovery, the live FFA5 read, FF81 initialization, and the FF82/FF8A watering notification path work.

This is a diagnostic-only change. It does not change GATT discovery, cache clearing, notification registration, protocol packets, or watering behavior.

## New log entry

When the integration attempts to subscribe to FFA5, it now logs one structured inventory entry:

`Hunter FFA5 backend GATT inventory`

The entry includes:

- Bleak backend class;
- ESPHome proxy firmware version, when exposed by the backend;
- backend feature flags;
- native backend characteristic count;
- whether native backend services contain FFA5 as a characteristic;
- native FFA5 handle when present;
- descriptors at ATT handles `0x0063`, `0x0064`, and `0x0065`, including their parent characteristic UUID and handle;
- recovered FFA5 value and CCCD handles.

The recovered integration-side Bleak characteristic is deliberately kept separate from the backend's native service collection. The diagnostic should expose whether the backend still reports FFA5's declaration/value/CCCD as descriptors owned by the preceding characteristic.

## Interpretation

- **Native FFA5 absent; handle 100 appears as a descriptor:** the backend service collection does not represent the recovered FFA5 value as a native characteristic. The proxy's notification registration is still attempted with the recovered characteristic object, and error 135 remains consistent with a proxy-side GATT handle/cache mismatch.
- **Native FFA5 present at handle 100, but error 135 persists:** investigate below the integration's reconstructed Bleak object, including the proxy's internal GATT client cache and ESP-IDF notification-registration result.
- **Error changes to handle 101:** investigate the CCCD write stage rather than the initial characteristic notification-registration stage.
- **FFA5 succeeds:** retain the full inventory and proxy version as evidence that the issue is resolved in that environment.

The log alone does not prove whether a malformed native service collection originated in ESP-IDF discovery/cache handling or in ESPHome's proxy service-response construction. It records the backend view needed to narrow that boundary.

## Safety and compatibility

FFA5 subscription remains best-effort. Do not make it fatal: the FFA5 live read supplies the client ID used by FF81 initialization, and current watering operation has been validated independently through FF83 commands, FF82 state notifications, and FF8A countdown notifications.

No manual CCCD write or direct raw-handle workaround is introduced. The integration continues to pass the reconstructed Bleak characteristic object to the existing backend notification method.

## Hardware validation

Use the regression baseline in [2026-12-20 hardware validation](hardware-validation-20261220-ffa5-notify-and-watering.md). After installing this diagnostic branch and reconnecting the controller, collect:

1. `Hunter FFA5 backend GATT inventory`;
2. `Hunter notification subscription failed` for FFA5, if it persists;
3. ESPHome proxy logs for the same connection, including service discovery and notify registration;
4. proxy firmware version.

Compare the native backend inventory with Android's captured FFA5 declaration/value/CCCD handles 99/100/101. Keep the existing successful watering test unchanged.
