# Which notes will play

December 21, 2026 · Factrack server

## Findings and fixes

- With **Only community notes** selected and no community match, the editor counted a local note as selected for playback. The editor now calculates the preview from the playback source. The local copy remains editable and has its own label.
- The same setup showed a local note in the editor but returned an empty list from **Copy current notes**. Copy, template, download and import checks now use the editor’s source. Copying the saved note and pasting it back leaves it unchanged.
- The amount labels omitted Maximalist and could blame spacing for every exclusion, including filtered notes. The editor now checks all four amounts, hides the old selection during edits and links directly to playback settings.
- The editor told people to look for the best notes at the top of a list arranged by time. **Raise priority** now explains what changes. The new label and guidance leave the note’s timestamp and the playback algorithm alone.

## Checks

- Reproduced the false selection and the empty copy with a sample title. The saved note remained intact.
- Passed 40 targeted server tests, including all three source settings with and without a community match, all four amounts, import, regeneration and sharing.
- Passed 48 local page checks including local-only labels, a Maximalist-only selection, copied notes, default cancellation, stale previews and priority changes without timing changes.
- Added browser checks for community-only and mixed previews, download source, hiding stale badges, and the import summary.

No production media or saved notes were changed.
