# Subtitle timing and recovery, 20 December 2026

## Reproduction

In The Dark Knight (2008), the public dinner-scene note starts at 20:55.484. The corresponding cue in the reported copy starts at 20:55.130. The last cue ends 450.348 seconds after the reference runtime. With no dialogue text matches, the old server interpreted that difference as a speed conversion, multiplying the timeline by 25025/24000. That put the note at 21:49.103 and changed its duration from 7.1 to 7.403 seconds. Merging then fitting again reported normal speed even though the first pass had already moved the notes.

A local replay used numeric cue boundaries and synthetic text in different languages. Both the direct and merge-then-fit paths now place the note at 20:55.130. The direct path found 238 consistent cue boundaries across 249 distinct reference times. The largest change from the published timing across all 61 notes dropped from 369.860 seconds to 0.465 seconds. No media or private subtitle contents are included.

## Regression checks

- Require a clear winner across three speeds, at least eight distinct matching cue boundaries, three distinct anchors and two minutes of coverage. Check agreement across the timeline. Keep timing evidence separate from text matches. One or two stray short matches in a translation previously caused almost all notes to disappear.
- Check both real PAL conversions, credits of different lengths, repeated and out-of-order cues, one-scene clusters, ambiguous or partial clocks, invalid timestamps, partial streaming feeds, edited scenes and a second fit after merging. Keep authored offsets relative to the dialogue.
- Confirm the player API leaves the fitted flag off without evidence. Recheck now-playing status after a subtitle change.
- Exercise the second multipart copy, subtitle path conflicts, failure writing a new receipt, a failed replacement import and warnings where saving notes succeeds but writing the subtitle fails. Retain existing files whose ownership cannot be proved.

## Results

The focused server run passed 172 tests. Two distinct-Unicode-path cases skipped on the Mac filesystem. A separate seeded timing sweep passed 400 cases across 100 timelines, covering normal speed, two speed conversions with timing noise and unrelated subtitles. The release workflow runs the full Linux suite, a browser walkthrough and container checks.
