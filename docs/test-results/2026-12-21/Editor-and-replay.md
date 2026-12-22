# Note editing and playback history

December 21, 2026 · Follow-up to 0.5.2

## Reproduced and fixed

| What happened | What changed |
| --- | --- |
| Restore could run the action for a rejected note. Both controls used the same selector. | Look up each button within its own list. Backups keep their confirmation. |
| Putting a note back could remove it from the list even when dialogue was missing. It could also appear in both lists after saving and reopening the title. | Clear old cues on refresh and check for dialogue first. Keep the rejection until the replacement is saved. The combined library accepts only removals from the existing list alongside new notes. |
| Sending to Plex could replace an unsaved draft. A double click could start two saves. | Block competing title changes through the save and refresh. A failed save or Undo keeps the text editable. Hide stale notes and sharing controls if a write succeeds but the refresh fails. |
| Editing one note shortened an unrelated note from 13.8 seconds to 6 seconds. | Calculate a new display duration only for new or rewritten text. Review and proof edits keep the existing duration. |
| Rewinding into a skipped fact showed it twice. A short connection drop moved watched facts into the skipped list. | Rebuild history at the rewind point. During an interruption hide the old screen and remember seen IDs for up to 30 seconds for the same session, device, item and cut. A stop or screen change clears them. |
| Now playing said “In sync” when there were no facts. | Show “Playing” while waiting for facts, when facts are unavailable or when timing is uncertain. |

## Verification

- Replayed the original 14 cases against rendered pages with sample data. Ten failed on 0.5.2. All 14 passed after the changes. The expanded run passed 24 of 24, including a failed Undo, a delayed save, missing dialogue after a refresh, a review-only edit, a changed session, a real stop and an expired reconnect window.
- Passed 175 playback assertions at speeds from 0.25× through 4×. Checked boundaries and jumps against two playback examples.
- Passed 237 tests and 10 subtests across the pipeline, GitHub sharing, Now playing, split dialogue, subtitle clocks and edition fitting. The new save and reopen case failed before the combined library fix. It also verifies that an outdated revision is refused and that unrelated edits retain the other rejections.
- Added Chromium and WebKit coverage to the walkthrough for backup confirmation, unsaved edits, failed saves and Undo, custom timing, replay, reconnects and missing notes. The local page checks used a simulated document. The browser walkthrough runs in CI.
- Used disposable fixtures for writes. No real notes were submitted or changed.
