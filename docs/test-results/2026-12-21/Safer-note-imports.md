# Safer note imports and draft replacement

December 21, 2026 · Factrack server

## Problems found and fixes

- Replacing a local set with two pasted notes, one missing its proof, saved just the valid note and published it. The server now refuses the whole replacement if any row has a problem. Adding the valid notes separately still works. The paste remains available for corrections.
- Checking additions and then replacing could give different totals. A local repeat can count as a new note when starting over. The editor now checks replacement separately, shows both counts and focuses **Keep current notes**. Only an explicit confirmation saves the replacement. Changing the paste or the saved revision invalidates the preview.
- With clipboard access blocked, copying a template could overwrite a paste that had already passed its check. A separate read-only field now holds the text to copy manually.
- The old menu obscured the difference between keeping and replacing drafts. **Find more** explains that it keeps every note. **Replace unchecked drafts** warns about older unchecked edits. Actions stay locked while the server is working on the title.

## Verification

- The incomplete replacement test failed before the change. All three targeted tests then passed, covering partial imports, clean replacement, backup behavior and stale pages. The incomplete attempt left the existing notes and subtitle bytes unchanged.
- The clipboard simulation reproduced the overwritten paste. All 40 local page checks passed after the fixes.
- The browser suite now checks the two counts, blocked copying, Enter to keep notes, Escape to cancel, one confirmed write, menu bounds at 360 pixels and the controls while a job is queued.

Tests used sample notes and temporary media files. No production notes or subtitles were edited.
