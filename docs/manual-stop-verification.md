# Manual STOP and remaining-time hardware verification

This is an opt-in physical-controller test. It is separate from the automatic
timed-shutoff test. Run it only when the selected zone can safely discharge
water, remain beside the controller, and be ready to stop the test locally if
Home Assistant or the Bluetooth proxy becomes unavailable.

## Preconditions

- The Hunter BTT is connected through the intended ESPHome Bluetooth proxy.
- Second-generation initialization has completed and valve control is ready.
- Zone 1 and its downstream area are safe to water.
- No schedule or other person is relying on the zone.
- Set **Manual Runtime Setting** to 1 minute (60 seconds), providing enough
  time to issue STOP while the valve is open.

## Test A: explicit manual STOP while watering

1. Start Zone 1 from Home Assistant.
2. Confirm the physical valve opens.
3. Confirm the log contains the FF83 `START_ARM` write and fresh FF8A and FF82
   notifications. The FF82 Zone 1 state should be `0x05` (running).
4. Wait approximately 10 seconds; do not wait for the 60-second timer to expire.
5. Press **Stop Watering** in Home Assistant while the valve is still open.
6. Confirm the physical valve closes promptly.
7. Confirm the log contains one FF83 `STOP` write with payload
   `01 00 02 01 00 02 01 00 00 00 00 00`.
8. Confirm a fresh FF82 notification arrives after that write and reports both
   zone states as `0x01` (stopped). A cached stopped notification from before
   the STOP command must not satisfy this check.
9. Confirm the Remaining Time sensor becomes `00:00`.

**Pass criteria:** the STOP GATT write completes, a post-write FF82 packet
confirms both zones stopped, and the physical valve closes before the
programmed 60-second duration expires.

A successful GATT write without a fresh FF82 stopped-state notification is
not a pass. If confirmation times out, treat the controller state as unknown
and inspect the valve physically before another command.

## Test B: remaining-time display

1. Set **Manual Runtime Setting** to 1 minute.
2. Start Zone 1 and observe the **Manual Runtime** and **Remaining Time**
   sensors.
3. The runtime sensor should show `01:00`.
4. The remaining-time sensor should decrement in MM:SS as FF8A countdown
   notifications arrive (for example, `00:59`, `00:58`, ...).
5. Press STOP while the valve is open; the remaining-time sensor should become
   `00:00` after FF82 confirms stopped.

The integration treats FF82 as authoritative for whether watering is active.
FF8A supplies the countdown while FF82 reports a running zone. The controller
returns FF8A to the programmed duration when a run completes; that reset must
not be displayed as an increase in remaining time after completion.

## Evidence to retain

Capture the Home Assistant log from before START through the physical closure.
Keep the timestamps and these records:

- FF83 START_ARM write begin/completed
- FF8A countdown sequence numbers and payloads
- FF82 running-state notification
- FF83 STOP write begin/completed
- FF82 stopped-state notification sequence and payload
- Any transaction timeout or retry

Do not enable broad BLE backend DEBUG logging solely for this test; the
integration's transaction INFO records are sufficient.
