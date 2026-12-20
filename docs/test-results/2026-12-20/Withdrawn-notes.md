# Note totals after a catalog withdrawal

December 20, 2026 · Follow-up to 0.4.20

## What happened

A queue replay published one community note, removed the catalog entry and let the cache expire. The title correctly changed to **No track yet**, but it still contributed one note to the library. A later outage could also change that status based on a subtitle file left from the previous export.

## Fix

When the server confirms there is no current track, clear the previous note totals, review count, source and timing summary. A scheduled index check also corrects an older stale count. Keep existing subtitle files intact and explain that a player can still show an earlier export. An unavailable repository keeps the previous status and counts.

## Verification

Three of five new tests reproduced the problem before the fix. All 71 focused tests passed after it. A separate queue replay used temporary files and a mock catalog. It checked a late subtitle, a new publication, withdrawal after cache expiry and republication. The count went from one to zero and back to one. The original dialogue stayed unchanged and the provider was never initialized.
