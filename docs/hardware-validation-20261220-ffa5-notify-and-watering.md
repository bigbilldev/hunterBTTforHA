# Hardware validation: ESPHome 2026.12.1, FFA5 notification, and Zone 1 watering

**Test date:** 2026-12-20  
**ESPHome Bluetooth proxy:** 2026.12.1 (Olimex ESP32-POE-ISO)  
**Controller address:** `F0:5E:CD:1C:BB:B4`  
**Controller generation:** Second generation  
**Test:** Zone 1 manual start for 10 seconds, followed by manual stop

## Result

**Successful watering control with one unresolved, nonfatal FFA5 notification-registration failure.**

The Home Assistant integration discovered and initialized the controller. It recovered the FFA5 characteristic from its declaration, read the FFA5 client ID, wrote the FF81 initialization packet, read FF82 state, and synchronized FF83 state. FFA5 notification registration still failed with ESPHome GATT error 135 (Illegal parameter) at value handle `0x0064`.

Despite that FFA5 notification failure, the watering command path worked:

- FF83 start/state write completed.
- FF82 reported Zone 1 `open/running`.
- Ten FF8A notification sequence increments had been observed by the stop transaction.
- FF83 stop/state write completed.
- FF82 reported Zone 1 `closed/stopped`.

This validates the operational FF83/FF82/FF8A path on the tested controller and proxy. It does **not** resolve the FFA5 notification-registration defect.

## Initialization evidence

At 09:16:29 local time:

- FFA5 was recovered from its declaration.
- Notification registration failed at handle 100 with error 135.
- FF81 initialization packet was written using the FFA5 client ID (14 bytes).
- FF82 reported both zones stopped.
- FF83 state synchronization write completed (35 ms).
- Second-generation initialization completed and the integration initialized successfully.

The FFA5 failure is best-effort and did not abort initialization.

## Manual watering evidence

At 09:19:33.801 local time, the FF83 write began:

```text
write_id=2 attempt=1/3 command=FF83_STATE
payload=01 00 01 00 01 01 00 00 00 00 00 00
ff82_sequence=0 ff8a_sequence=0 ff8f_sequence=0
```

At 09:19:33.915, FF82 reported:

```text
zone1=open/running zone2=closed/stopped
```

At 09:19:44.667 local time, the FF83 stop/state write began:

```text
write_id=3 attempt=1/3 command=FF83_STATE
payload=01 00 01 00 00 01 00 00 00 00 00 00
ff82_sequence=1 ff8a_sequence=10 ff8f_sequence=0
```

At 09:19:45.000, FF82 reported:

```text
zone1=closed/stopped zone2=closed/stopped
```

Both FF83 writes completed successfully. The FF82 state transitions provide controller-reported confirmation rather than relying solely on write completion.

## Remaining FFA5 issue

The notification failure is:

```text
uuid=0000ffa5-0000-1000-8000-00805f9b34fb
handle=100
properties=['notify', 'read']
error=135
description=Illegal parameter
```

Android's captured ATT layout identifies:

| Attribute | Handle |
|---|---:|
| FFA5 declaration | `0x0063` |
| FFA5 value | `0x0064` |
| FFA5 CCCD | `0x0065` |

The integration can reconstruct FFA5 and read its value, but the ESPHome/Bleak notification registration still fails against the value handle. This error is distinct from a CCCD write failure at `0x0065`. The successful FF82 and FF8A activity shows that notification operation is not globally broken.

The initial log also contained a `ConfigEntryNotReady` message saying the BLE device could not be located. The same address was subsequently discovered, connected, initialized, and controlled successfully. Treat this as a transient discovery/retry observation unless it recurs.

## Regression baseline

Use this test as a hardware regression baseline:

1. With the Olimex proxy on ESPHome 2026.12.1, discover and initialize the second-generation Hunter controller.
2. Confirm FFA5 live read and FF81 initialization succeed even if FFA5 notification registration reports error 135.
3. Start Zone 1 for 10 seconds.
4. Confirm FF82 reports Zone 1 running.
5. Confirm FF8A countdown notifications are received (the captured stop transaction observed ten sequence increments).
6. Stop Zone 1.
7. Confirm FF82 reports Zone 1 stopped.

Expected result: watering start and stop are confirmed by FF82; FF8A countdown notifications arrive; FFA5 notification error remains independently observable and must not break watering control.

## Scope and safety

This record documents one hardware test and does not claim that FFA5 notification registration is fixed. Do not make FFA5 notification failure fatal, alter the recovered FFA5 read/FF81 initialization path, or change FF83/FF82/FF8A control behavior as part of the diagnostic investigation without new evidence.
