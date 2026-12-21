# Subtitle timing and rendering checks

## Invalid lines could put a note back in a missing scene

The player upload route accepted a line with a reversed or zero-length interval. In a three-note example, it restored a missing middle note and cut the reported runtime from 192 seconds to 14 seconds. A segment clipped entirely before playback could also produce a note at time zero.

The fitter now ignores unusable lines before matching, merging or changing session state. An upload without visible dialogue returns a clear error. The raw parser keeps the original order and timestamp map behavior. The fit uses stable chronological order and the latest valid end, so an overlapping or misplaced short cue cannot truncate the track. A partially visible first line still counts.

## Fitting twice could shift a note again

A player can request a track already fitted to one copy and fit that result again. When dialogue identified a frame rate change, the first fit scaled note times but kept the previous spacing between their anchors. The second fit moved delayed notes by up to 291 milliseconds in a controlled test.

The merge now transforms the anchor and neighbouring lines using the same speed as their note. Across 144 combinations of speeds, offsets, deliberate delays, direct matches, nearby matches, mixed matches and translations, 60 changed on the second fit before the fix. All 144 kept the same note IDs, start times and durations after it.

## Combined subtitles

Rendering used to examine every line at every time boundary. It now tracks which lines are active and preserves their source order, including coincident starts, end-to-start transitions and overlapping voices.

| Dialogue cues | Previous CPU time | Updated CPU time |
| ---: | ---: | ---: |
| 700 | 17.31 ms | 4.13 ms |
| 1,700 | 88.37 ms | 10.21 ms |
| 3,200 | 299.92 ms | 19.53 ms |

Medians of three renders per size inside a container limited to half a core and 256 MiB. The generated files were byte-identical for every size and 600 randomized overlap tests. This measures rendering only.

A separate read-only check of 43 copies with 2,056 notes and 64,958 dialogue cues matched every previous playback result. The tests used no live exports or changes to review status.
