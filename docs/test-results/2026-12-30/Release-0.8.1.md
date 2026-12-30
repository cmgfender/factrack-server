# Factrack Server 0.8.1 integration checks

Combined the 0.8.0 server with the changes from #122 and #153–#158. Kept the current setup tutorials when resolving the older README change. Verified the public Unraid support thread and matched the URLs in the listing and repository profile.

## Local checks

- 193 checks passed on the combined server, including isolated watcher, playback and shutdown harnesses. Used simulated media services and real local FFmpeg files.
- All 287 cases in the shared fit data passed, including 179 sync cases. Both timing search regressions passed.
- The package, Settings entry, expected release tag, README and Unraid changelog matched. Both XML files parsed.

## Investigating the CI stall

Several runs stopped printing progress around two thirds of the way through the suite. The new per-test diagnostics identified a stall in the web tests, with background workers still running. The fixture replaced sleep for the whole process. This could make periodic workers run continuously while the test was waiting. Scope the clock to the web fixture and preserve unrelated waits. Let the folder webhook test run its own delayed worker with normal sleep and without starting periodic watchers. Production request handling, limits and all existing checks are unchanged.

For CI results and the exact tested revision see [the combined release PR](https://github.com/cmgfender/factrack-server/pull/159). A live household library was not used.
