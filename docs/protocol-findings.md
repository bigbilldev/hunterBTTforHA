# Hunter BTT201 protocol findings and control model

Last updated: 2026-12-03

## Native Android evidence

The Android 6.1.49 application was inspected using the extracted `main.js` and decompiled `classes.dex` protocol classes. These findings are protocol evidence, not assumptions based on the current Home Assistant implementation.

### FF83 is a complete 12-byte state record

`Second_83_Protocol.a()` serializes these fields in order:

| Byte | Field |
|---:|---|
| 0 | enabled |
| 1 | suspendWatering |
| 2 | zone1Enabled |
| 3 | zone1Mode |
| 4 | zone1EnableManual |
| 5 | zone2Enabled |
| 6 | zone2Mode |
| 7 | zone2EnableManual |
| 8 | runAllHH |
| 9 | runAllMM |
| 10 | runAllSS |
| 11 | specialSetting |

An individual-zone command is a full state write. The Android app changes the selected zone's manual-enable flag, preserves the other zone's manual flag when that zone is still running, and sets `specialSetting = 0`.

- Start Zone 1: set byte 4; retain Zone 2 byte 7 when Zone 2 is active.
- Start Zone 2: set byte 7; retain Zone 1 byte 4 when Zone 1 is active.
- Stop Zone 1: clear byte 4; retain Zone 2 byte 7 when Zone 2 remains active.
- Stop Zone 2: clear byte 7; retain Zone 1 byte 4 when Zone 1 remains active.
- Global STOP: clear bytes 4 and 7 and set byte 11 to zero.

The previously captured packet `01 00 02 01 00 02 01 00 00 00 00 00` is not the native individual-zone STOP state update. It must not be reused to stop one zone independently. Global STOP should be represented as the full FF83 state with both manual flags cleared.

### FF82 reports both zones independently

`Second_82_Protocol` contains separate fields for each zone's manual and external-manual flags and separate `zone1State` and `zone2State` values. The serialized state offsets are:

| Byte | Field |
|---:|---|
| 0–3 | enabled, suspendWatering, zone1Enabled, zone1Mode |
| 4–5 | zone1EnableManual, zone1EnableExtManual |
| 6–9 | zone2Enabled, zone2Mode, zone2EnableManual, zone2EnableExtManual |
| 10 | zone1State |
| 11 | zone2State |
| 12 | zone1Conflict |
| 13 | zone2Conflict |

The Home Assistant state model must keep each zone's running state and countdown independently. The app also treats FF82 state `0x11` as a manual-running state (alongside the observed `0x05` and `0x09` active states). A single `active_zone` field is retained only as a legacy convenience; it cannot represent simultaneous watering.

### FF8A and FF8F share the same native 16-byte countdown record

Both `Second_8A_Protocol` and `Second_8F_Protocol` serialize and parse this layout:

| Byte | Field |
|---:|---|
| 0 | type |
| 1–3 | timer run: `tmRunHour/Minute/Second` |
| 4–6 | cycling run: `cmRunHour/Minute/Second` |
| 7–9 | cycling soak: `cmSoakHour/Minute/Second` |
| 10–12 | manual run: `mRunHour/Minute/Second` |
| 13–15 | external manual run: `emHour/Minute/Second` |

Type values used by the app include 1 (timer), 2 (cycling run), 4 (cycling soak), 8 (manual run), and 16 (external manual). The characteristic identifies the zone: FF8A is Zone 1 and FF8F is Zone 2. Byte 1 is a timer hour field, not a zone identifier. Empty/default type 0 and stop/reset type 6 are non-runtime records.

This corrects the reversed layout previously introduced in PR #60. Its tests and fixtures must use type byte 0 and the native offsets above.

## Home Assistant implementation requirements

1. Read and retain the current FF83 state before issuing manual commands.
2. Build each individual START/STOP by changing only the selected manual-enable flag and preserving the peer zone's live state.
3. Keep global STOP distinct: clear both manual flags.
4. Continue serializing FF83 writes and preserve STOP preemption of a START awaiting FF8A/FF8F or FF82 confirmation.
5. Keep per-zone running flags, countdowns, and deadlines; FF82 supplies authoritative valve state and FF8A/FF8F supply each zone's timer.
6. Test simultaneous starts, either individual stop while the peer remains active, global stop, and both countdown streams independently.

## Separate transport-discovery issue: FF83 absent from an ESPHome proxy GATT dump

The uploaded *Integration Architecture Issues.txt* records a separate observation: FF86 resolved in a Bleak service lookup, while FF83 returned `None`; the same dump exposed writable FFA0/FFA1 but did not show FF83. Earlier direct-device captures had shown FF83.

This discrepancy is not proof that FFA0 or FFA1 are an FF83 alias. The integration must not redirect control writes to either UUID without packet-level evidence. When FF83 is absent from the discovered GATT database, keep valve control unavailable and report the discovered writable characteristics. The transport mapping remains an open diagnostic question, separate from the native Android FF83 payload semantics.

## Source artifacts inspected

- Android app bundle JavaScript: `main.js`, including `TwoSchedulePage.startZmIrrigation`, `stopZmIrrigation`, and `stopZmAllIrrigation`.
- Decompiled `Second_82_Protocol.java`.
- Decompiled `Second_83_Protocol.java`.
- Decompiled `Second_8A_Protocol.java`.
- Decompiled `Second_8F_Protocol.java`.
