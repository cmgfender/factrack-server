# Scheduled checks on large libraries

December 20, 2026 · Server 0.4.20

## Findings and fixes

- A scheduled scan opened videos to find dialogue before learning that no catalog listed the title and writing required playback or a manual request. The scheduler now checks the indexes first. Missing, stale or unavailable indexes, cached notes, saved tracks, local edits and subtitle retries retain the normal processing path.
- Restarting during a retry reset the previous subtitle failure or error to **Not started**. The queue now remembers the previous message and restores the issue for a later retry.
- A community update could use the ordinary new-title queue when all notes were removed. That queue could start generation. Community refreshes and retries with new-title scanning disabled now use the community-only path. The worker checks permission before initializing a provider.
- A slow lookup could enqueue an outdated key after the library changed. The scheduler checks item identity under the scan lock before enqueueing.

## Verification

Six initial regression cases failed before the scheduling and restart fixes. A switch during a lookup, five queue routing cases and a provider initialization check also reproduced failures. The focused rerun passed 66 tests covering these paths and related freshness, settings, connection and playback behavior.

A synthetic 15,063-item replay used a mock repository, disabled the worker and rejected any attempted media reads or generation. With 37 unchanged ready items, the first check queued 335 catalog matches and 170 subtitle retries. It resolved 14,521 unlisted items without opening a video. A second pass queued nothing twice. Both passes shared one catalog request. Restarting from the stored state retained the 170 retries and all 37 ready records.

The replay measures scheduling decisions. Actual subtitle availability, timing and note quality require a separate check on each copy.
