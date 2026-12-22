# Protecting note edits when work overlaps

December 21, 2026 · Follow-up to the [editor and playback checks](Editor-and-replay.md)

## Findings and fixes

| Reproduction | Repair |
| --- | --- |
| Two tabs saved the same revision. Both reported success and the slower request erased the first save. | Compare the revision again at the final write, under a lock shared by all copies of the title. Fitting dialogue, validation and network reads stay outside that lock. |
| A page that was still loading could receive old text paired with the newer revision. | Capture the revision before loading the editor. A later save from that stale view receives a conflict. |
| Hiding a community note left the revision unchanged. An older tab could bring it back or hide a newly arrived note. | Include the title, source, local visibility settings and community content in the revision. Apply the check to imports and backup restores. Keep pasted text and require a new check when a refresh changes the revision. |
| A failed local write could leave a community note hidden. | Prepare a recovery copy of an existing visibility file before changing it. On a note write error, rename the previous file back or remove a newly created one. Remove the temporary output of a failed flush. |
| Find more and regeneration could overwrite edits saved while a request was running. | Compare saved notes with the starting copy before replacing them. Also check partial results, filling gaps and removal of old copies. Ordinary refreshes no longer write an old copy of the notes back. |

## Retests

- Four editor and storage cases and two background cases reproduced the failures before the repairs. The expanded targeted run passed 12 cases, including stale imports, restoring an older backup after refreshing the page, a failed flush, both visibility file states, and four kinds of background work.
- The first broader run passed 177 checks across media sources, filling gaps, sharing, the pipeline and subtitle ownership. The simulated pages passed 26 checks including import revalidation and draft preservation.
- Twelve rounds of three simultaneous requests used both local-only and combined libraries. Each round committed exactly one draft, returned a conflict to the other two and preserved the correct text. Repeating each successful request with the original revision simulated losing the response. All 12 retries returned conflicts and left the saved data unchanged.
- All writes used disposable fixtures. The locking checks cover one running server process. The storage tests simulate reported write failures, without cutting power to a live machine. Older clients that omit revisions can still save, so the server can only detect changes made after those requests start.
