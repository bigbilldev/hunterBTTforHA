# Hunter BTT BTT-200 hardware validation: Zone 2 START and common STOP

This checklist validates the zone-specific FF83 START ARM correction on a physical two-zone Hunter BTT-200. Unit tests validate packet construction and transaction confirmation handling; they do not replace this hardware check.

## Preconditions and safety

- Use a BTT-200 with both valves connected and the integration reporting two zones.
- Ensure both irrigation areas can safely receive water. Inspect hoses, emitters, and the surrounding area before testing.
- Choose a short runtime (10–15 seconds) and supervise the valves throughout. Keep the common STOP control immediately available.
- Do not run this test if either zone could cause flooding or property damage.

## Test procedure

1. Start Zone 2 using the Home Assistant **Start Watering Zone 2** button with the short runtime.
2. Confirm that only the physical Zone 2 valve opens; Zone 1 must remain closed.
3. Confirm the transaction completes with a fresh FF8A countdown consistent with the requested runtime and a fresh FF82 state showing Zone 2 active. Capture the FF83 log payload and verify it is `01 00 01 01 00 01 01 01 00 00 00 00`.
4. Press the single common **Stop Watering** button.
5. Confirm both physical valves are closed and fresh FF82 state reports both zones stopped. Verify the FF83 STOP payload remains `01 00 02 01 00 02 01 00 00 00 00`.
6. Repeat once if the first run was interrupted or the observed state was ambiguous. Record the controller model, firmware revision, runtime, timestamps, FF8A/FF82 observations, and physical valve results.

## Acceptance criteria

- Zone 2 START opens Zone 2 only, not Zone 1.
- FF8A countdown and FF82 requested-zone-active confirmations both succeed.
- Common STOP closes both zones and retains the existing global STOP payload.
- No protocol retries, relaxed confirmation rules, or altered STOP behavior are introduced by this change.

Record hardware validation as **not yet performed** until the physical test results are attached to the pull request.
