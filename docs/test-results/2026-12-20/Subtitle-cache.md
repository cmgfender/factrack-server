# Subtitle cache recovery and playback timing

December 20, 2026

## Reproduction and fix

- A nonempty cached file with a timestamp but no dialogue hid a usable second subtitle. A damaged conversion could also be reused indefinitely. Validate the cues, retry the source into a temporary file and publish only a readable result. Return the validated cues directly to the server.
- A temporary failure to probe an unchanged video discarded a previously confirmed timing adjustment. Load the saved timing before probing. Recalculate a damaged fit from the same video's cue starts and read the video again if those starts are invalid. Recheck a changed subtitle and a replaced video separately.
- A malformed stream report or a nonfinite packet time could abort subtitle discovery. Ignore invalid reports and individual unreadable times. Reject zero-length or reversed dialogue cues while preserving the other lines.
- Repeated reads probed unchanged videos again. Keep a bounded list of successful stream choices keyed by video identity. Check for new external subtitles first and retry failed probes and higher priority streams.

## Results

The first ten new cache and timing cases failed before the repair. Six additional cases reproduced invalid cue, repeated read and malformed probe problems. A separate replay raised an exception on a nonfinite packet time.

The broader local pass had 330 passes and three filesystem skips. After the packet time fix, 186 focused checks passed with the same three skips. The Mac filesystem folds two Unicode spellings together and rejects one filename used by the tests.

An isolated FFmpeg test used a synthetic MKV with 80 cues. Six reads including a damaged cache took one video probe and two extractions. External subtitle offsets of 7.5 seconds early and 4.5 seconds late both returned to the exact expected cue times. A damaged fit recovered with the probe unavailable. An older replacement file at the same path triggered a new probe and supplied its own dialogue. The source subtitle remained unchanged.
