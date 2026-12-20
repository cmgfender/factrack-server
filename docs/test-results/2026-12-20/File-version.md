# Media folder version selection, 20 December 2026

A folder player could select the second file for video and subtitles while the notes endpoint still timed the first file. An isolated container with two synthetic cuts returned the extended stream and matching subtitle for `version=1`. Its first note still appeared at 20 seconds instead of 40, and the extended scene was missing.

The three endpoints now use the same ordered list of accessible files and the same bounds for a requested version. The default stays on the first file. A request for a missing track still uses the existing error handling.

The regression test requests video bytes, follows the returned subtitle URL, and checks both the first note's timestamp and the presence of the extra scene. It repeats for the default, second version, upper and lower bounds and a return to the first version. The test uses synthetic data only.

## Repeat requests

The first fix for separate cuts in 0.4.16 repeated the initial timing work on every playback request. On the same 1,805 synthetic subtitle lines and 61 notes in isolated containers with half a CPU, two warm requests took 0.84 and 0.88 seconds on 0.4.15, then 1.77 and 1.82 seconds on 0.4.16. The updated code took 0.90 and 0.89 seconds with the same 235 timing matches. These measurements cover the merge and final sync on that sample. Actual response times depend on the library and hardware.

The server now keeps up to eight merged results, each at most one MiB. Each lookup covers the title, the original note layers and all dialogue lines and times. The cache holds a digest and serialized output. It keeps no copy of the input subtitle file. Hidden notes and player preferences are applied after the lookup.

Isolated checks passed for changed text at identical timestamps, changed timestamps, a corrected fact, hidden notes, independent return values, eviction and oversized results. A separate file API check returned the extended scene at the expected time and preserved the first version when switching back.
