# Joining playback while a movie is already running

December 21, 2026

## What happened

The browser could say “In sync” immediately after joining a Plex session. The first position can already be several seconds old. The session response we observed gave us the playback offset but no reliable time for that particular reading.

- A one-minute sample had one correction of about five seconds. The following 90-second sample advanced 90.05 seconds, with no correction over 88 milliseconds between samples.
- After letting the watcher go idle, the next position advanced by 10 seconds after about 7.2 seconds. This produced a 2.783-second correction. The following two corrections were 2 and 16 milliseconds.
- Simulating a player reporting every ten seconds reproduced this pattern at ten different starting points. A five-second-old first reading produced a single five-second correction. The observations are consistent with joining between reports. They cannot rule out a seek during the first sample.

## What changed

The browser says “Syncing…” and gives the next fact’s playback timestamp until a fresh position arrives. Repeated identical offsets leave the estimate in place. A later position restores the countdown. Paused, disconnected, stalled and missing-fact messages still take precedence. Starting to follow another screen or joining after a long observation gap can put the browser back in the waiting state.

The change leaves the player clock, the paired-device response, notifications and note timings alone. Playback can still correct its initial estimate. We observed server reports and did not measure the position against a physical television.

## Verification

- Both new position checks reproduced the gap before the change. Passed 149 focused tests and 10 subtests after the change, including a check that paired apps receive no browser status field.
- Passed 29 simulated page checks, 175 timing assertions and a repeat of the 25,000-position playback exercise.
- Added browser coverage for the first reading, timestamp, refreshed countdown and normal playback in the walkthrough.

## Earlier save checks

The [concurrent note fixes](Concurrent-note-edits.md) passed 642 tests, 10 subtests, 54 browser checks and the container checks on both the [pull request](https://github.com/cmgfender/factrack-server/actions/runs/50945466845) and [merged commit](https://github.com/cmgfender/factrack-server/actions/runs/50946097037). Both development images contained commit `e5dc7223293c9147e7700a61ac2443d5fc2860d1` and the stable images stayed on 0.5.2.
