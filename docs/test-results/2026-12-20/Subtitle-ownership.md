# Keeping older subtitles safe, 20 December 2026

## Problem and fix

Factrack recognized files moved with their video by remembering the contents of all subtitle receipts. A long-running server kept old entries even when a receipt was changed or removed. A subsequent cleanup could remove another copy of an older subtitle that a newly started server would have left alone.

The server now indexes the locations of current receipts, checks them again on a match, and updates the index when writing or removing a receipt. Duplicate receipts remain valid until the last one changes. A two-hash receipt left by a partial write applies only at its own path. An abandoned backup or a symlink cannot prove a move.

## Verification

Four tests reproduced stale or unfinished ownership records before the fix. They covered replaced receipts, duplicate receipts, external removal and interrupted replacement. Added two more regressions covering trailer cleanup, linked receipts and abandoned backups. Existing checks still exercise relocated folders, failed writes, user edits and startup recovery.

The final focused run passed 188 tests and skipped two filesystem-specific Unicode cases on macOS. Full Linux and container validation runs in CI.

A separate read-only comparison of older blocked files found no exact match to current or legacy trivia exports. Those files remain protected. The change does not infer ownership from the icon, the number of notes or the filename.
