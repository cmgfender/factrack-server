# Subtitle timing checks, 21 December 2026

## Problems reproduced and fixes

- Extra dialogue beside a translated line could make the server miss a frame-rate conversion. With a 940 ms lead-in or delay, four extra cues among twelve reference lines were enough. In the longest generated example the last note was 359.596 seconds off. The server now checks nearby starts for a consistent offset across the film before choosing individual lines. It counts each distinct reference and each local start at most once in the final fit. A reference with more than eight possible starts in two seconds provides no evidence.
- Two different subtitle offsets could have equally strong support at the same speed. The server picked the one closer to zero. The winning offset now needs at least twice the support of a competing offset or speed. Where timing alone is inconclusive, the server leaves the reference clock alone.
- A single unrelated line at the edge of a 26-second edit could make the timing look reliable across the whole movie. The fit now checks both ends separately. When an outer quarter contains at least three primary reference lines, at least half must match. This guard applies to timestamp inference. Matching dialogue still handles real scene changes.

## Retest

- The nine new cases for neighboring lines and competing offsets failed on the previous code. During development six existing checks for lines 140 ms apart caught a loss of distinct matches. Choosing the nearest cues again around the median restored all six. Both edited-edge reproductions failed before the additional coverage check.
- All 173 focused checks passed, including 52 subtitle clock tests. The generated 10,500-case sweep covered nearby lines, ordinary offsets, competing offsets and speeds, edits, unrelated subtitles and partial feeds. The previous code missed all 1,500 crowded cases, chose a side in 1,500 ambiguous cases and trusted one changed ending. The updated fit passed all 10,500 and 1,080 mixed-language cases.
- The Dark Knight dinner-scene replay placed the fact at 20:55.130 for 7.1 seconds both directly and after merging and fitting again. It used numeric cue timing with substitute text.
- An isolated read-only comparison against 0.5.1 found identical results on 44 readable copies with 2,165 notes and 65,865 subtitle cues. Replaying 220 overlapping segments gave the same final results as whole files. This comparison measures timing changes. The text of the facts was left intact.
- All 49 playback response fingerprints matched the previous audit. The 90 active subtitle files matched their receipts, and the 28 archived originals were unchanged.
- The playback checks covered 180 clock scenarios with 180,090 samples, 360 alternate-cut cases, 36 concurrent cases and a simulated half hour across six players and seven receivers. Fifteen rounds of ten delivery checks covered delayed replies, stalls, pauses, profile changes and offline reads.
- The full local server run passed 596 checks. Three filename cases were skipped because the Mac filesystem treats two Unicode spellings as one file or refuses the test filename. The Linux run checks those cases.
