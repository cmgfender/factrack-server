# Factrack Server 0.7.1 regression scan

Tested against the 0.7.0 server on main at `c435c400`. All 18 new test methods reproduced failures on that baseline. All 18 passed with the fixes. Tests used temporary settings and libraries, controlled clocks and in-memory HTTP. No live server, app, notification service or user media was used.

## What failed and how it was fixed

| Area | Observed failure | Change |
| --- | --- | --- |
| Library selection | A delayed name match added an old folder movie after switching to Plex. More old matches ran afterward. | Cancel pending lookups on a switch or restore. Check cancellation under the scan lock before applying a reply. Network requests stay outside the lock. |
| Folder matches | A failed save changed the in-memory matches. A later save quietly wrote the failed changes. | Update a copy and publish it to the cache only after the file write succeeds. |
| Folder recovery | A write error stopped the lookup worker before the next title. Malformed rows could reach the scanner. | Log the failed match and continue. Filter damaged rows on load while retaining valid matches. |
| Playback | A stop during name resolution still delivered the old schedule. A four-second lookup delivered a position of zero with an already expired fact. | Resolve the receiver before the final position, schedule and playback checks. |
| Jellyfin and Emby | Out-of-range speed values could break the playback clock. | Fall back to normal speed for invalid rates. |
| Subtitles | Dialogue with many non-Latin characters was missed in UTF-16 and UTF-32 files without a byte-order mark. | Check the aligned timing arrow before the zero-byte heuristic. Tested both byte orders at both widths. |
| Undo | A clock correction could cause the newest undo copy to be removed immediately. Repeated restores exceeded retention. | Order saves after existing timestamps and apply the same retention limit after backup, restore and delete. |
| Backup failures | A short write left a partial undo entry. A malformed note count hid backup history. | Publish copies by rename only after copying succeeds. Count notes only in valid lists. |
| Notification destination | Waiting and failed messages followed an address change. Removing and reconnecting the same address could replay history. | Bind the queue to a saved destination revision and discard superseded work, including failed in-flight sends. |
| Title alerts | One film could trigger ready, review and failure alerts together. Retries still named recovered films. | Keep one outcome per library item. Rebuild failed batches from the remaining titles. |
| Media outages | A recovered Plex outage was retried while Emby was offline. | Track the source and reason on each pending outage. |

## Verification

- Local Python 3.13 ran 84 passing tests, including the 18 regressions and 66 existing tests for subtitle files, sidecar ownership, split dialogue and playback timing.
- Seven additional local web tests required FastAPI or Starlette. The pull request checks run the full suite with the server dependencies installed.
- Reproduce the focused checks from the repository root with `python -m unittest discover -s tests -p test_server_recovery.py -v`.
- Physical players, live webhook providers, Unraid storage and production upgrades remain outside this simulation. The release version and deployment are unchanged.
