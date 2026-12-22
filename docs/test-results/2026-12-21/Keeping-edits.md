# Keeping reviewed notes and corrections

December 21, 2026 · Factrack server

## What went wrong and how it changed

- Replacing drafts could discard checked notes and saved corrections when a new note reused the same ID. The server records local edits, keeps checked and edited notes intact and assigns a different ID to the new note. It also passes the protected facts into the request to avoid repeating them.
- After filling gaps, the server could reject a save or import with HTTP 400 and return an invalid download. An internal scheduling field had reached the public format. The server keeps the schedule and edit history locally and excludes them from validation and downloads.
- Imports could treat a different source URL, a correction to the second source, a quarter-second move or a duration change as unchanged. Imports now compare every source and the exact times. An unrelated correction keeps the custom duration, attribution and language.
- The editor showed 8.125 seconds as 8 seconds. An incomplete time such as `0::` could move a note to the start. The field now shows milliseconds when present and restores the previous time on invalid input.
- A backup created when a queued job finished could stay hidden until the page was reopened. The list now refreshes after completion and ignores older responses.

## Older libraries

An unchecked edit made before edit history was recorded can still look like an untouched draft. The confirmation explains this. **Find more** keeps every existing note. **Backups** can restore an earlier saved version when available.

## Local verification

- All nine regression cases failed before the fixes and passed afterward. They include two successive regenerations with reused IDs in server-only and mixed libraries, backup restoration, edits and imports after gap filling, download validation and four single-field corrections.
- The broader run passed 214 tests across gap filling, publishing, sharing, media sources and production behavior. The local filesystem refused the invalid filename needed by one test, which skipped.
- All 33 simulated page checks passed, including a new backup appearing without a reload. The timing field preserved 217,646 millisecond values across a 24-hour range and passed nine input format checks.
- The Now playing checks passed 175 assertions and a playback simulation covering 25,000 position updates, including rewinds and replays.

All checks used test data. No library files were changed and no notes were submitted for sharing.
