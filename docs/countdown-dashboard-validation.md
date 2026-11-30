# Hunter BTT countdown dashboard and validation

## Dashboard countdown (Phase 5)

The integration publishes a per-zone **End Time** timestamp sensor. Its value is the watering deadline, not a per-second remaining-time counter. The timestamp changes on start/stop and only when FF8A synchronization moves the deadline by at least two seconds.

Use a frontend card to calculate the displayed remaining time from that timestamp. The example below uses the community `custom:button-card` card, whose `update_interval` refreshes the presentation in the browser; it does not cause Home Assistant state writes or BLE traffic.

Replace the example entity ID with the entity ID created by your installation. Find it under **Settings → Devices & services → Hunter BTT device → Entities**.

### Zone 1

```yaml
type: custom:button-card
entity: sensor.hunter_btt_zone_1_end_time
name: Zone 1
icon: mdi:water
show_state: false
show_label: true
update_interval: 1000
label: |
  [[[
    const deadline = Date.parse(entity.state);
    if (!Number.isFinite(deadline)) return 'Idle';
    const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    if (remaining === 0) return 'Complete';
    const minutes = Math.floor(remaining / 60);
    const seconds = remaining % 60;
    return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
  ]]]
tap_action:
  action: more-info
```

### Zone 2

Copy the card and change the entity to `sensor.hunter_btt_zone_2_end_time` and the name to `Zone 2`. Zone 2's end-time sensor is created only for a two-zone controller.

The per-zone **End Time** timestamp is the supported countdown sensor. The legacy **Remaining Time** sensor is retired; existing registry entries are removed during setup. Use the End Time timestamp for a continuously ticking dashboard display.

## Phase 4 publication behavior

The coordinator forwards manager events to Home Assistant. The manager does not publish every FF8A tick. It publishes:
- start and stop transitions;
- FF82 valve/active-zone changes;
- battery value changes;
- an FF8A synchronization correction only when the published end time moves by at least two seconds.

The local countdown remains monotonic and continues ticking between publications. The published Unix deadline is converted by the sensor to a timezone-aware timestamp for Home Assistant.

## Phase 6 — physical-controller validation

Run these tests with the controller in a safe, supervised watering setup. Do not leave a valve running unattended. Record the controller model, zone, requested duration, local timestamps, relevant FF82/FF8A logs, and observed dashboard/Activity behavior.

| Test | Procedure | Expected result |
|---|---|---|
| Start | Start Zone 1 for 10 minutes | FF83 start sequence is unchanged; FF82 confirms Zone 1 active; Zone 1 End Time is populated; dashboard begins ticking |
| Stop | Stop a few seconds after start | FF82 confirms stopped; End Time clears; dashboard returns to Idle |
| Zone 2 | Repeat start/stop on Zone 2 (BTT-200 only) | Only Zone 2's deadline is populated; Zone 1 remains idle |
| Synchronization | Compare the published deadline with the FF8A countdown after start and during watering | Deadline remains stable across normal one-second FF8A ticks; a correction of at least two seconds is published |
| Expiration | Run a short duration to natural completion | Dashboard reaches Complete at the deadline; FF82 stopped state clears the End Time |
| Reconnect | While watering, briefly interrupt BLE reachability, then restore it | Countdown continues from its local deadline; reconnect restores FF82 state and FF8A can correct the deadline without restarting the run |
| Activity | Observe Home Assistant Activity/Logbook and entity history during a run | No per-second Home Assistant updates from FF8A; start/stop and genuine state/deadline corrections remain visible |

### Evidence to collect

- Screenshot of the Zone 1/Zone 2 dashboard cards at start, mid-run, and after stop/expiration.
- Sensor history for each End Time entity and verify the retired Remaining Time entity is no longer present.
- Activity/Logbook entries for the same interval.
- Log excerpt showing FF82 active, several FF8A ticks, FF82 stopped, and any reconnect/synchronization events.

A successful software test suite validates the publication logic but cannot substitute for this hardware validation.