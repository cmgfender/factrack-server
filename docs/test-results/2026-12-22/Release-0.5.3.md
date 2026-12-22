# Factrack server 0.5.3 release checks

The [last application change](https://github.com/cmgfender/factrack-server/actions/runs/50963575802) passed 661 tests, 10 subtests, 56 browser checks and the container checks. Its development image matched the merged revision on AMD64 and ARM64.

With the v0.5.3 tag checks enabled, 178 targeted tests and 10 subtests passed. The package, Settings card, Unraid change list, README image pin and [release notes](../../releases/v0.5.3.md) agree. The browser suite checks that someone who dismissed the previous version still sees the new card.

## What changed since 0.5.2

- [Editor and playback history](../2026-12-21/Editor-and-replay.md) and [overlapping saves](../2026-12-21/Concurrent-note-edits.md) cover recovery of unsaved drafts, restore controls and playback after rewinding.
- [Joining playback](../2026-12-21/Joining-playback.md) explains why a fresh Plex position matters for the countdown.
- [Keeping corrections](../2026-12-21/Keeping-edits.md) and [checking replacements](../2026-12-21/Safer-note-imports.md) cover preserving reviewed notes and rejecting incomplete imports.
- [Playback selection](../2026-12-21/Playback-preview.md) covers all four amounts, exports and source filters.
- [Settings and setup](../2026-12-21/Settings-recovery.md) covers blank limits, interrupted responses and password removal.
- [Library and Now playing](../2026-12-21/Library-and-playback.md) covers no-usage jobs, changed previews, partial scans and keyboard focus.

Release verification uses disposable data for writes. Browser playback checks use simulated player reports. No community submission is needed.
