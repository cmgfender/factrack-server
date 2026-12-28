# Factrack Server 0.7.1 regression scan

Tested against the 0.7.0 server on main at `c435c400`. 23 regression tests reproduced failures on that baseline. Two more check the new recovery safeguards. All 25 passed with the fixes. Tests used temporary settings and libraries, controlled clocks and in-memory HTTP. No live server, app, notification service or user media was used.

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
| Full restore | Disk exhaustion left mixed titles. Retrying then put that mixed library in the undo archive. A failure on the final settings rename also left earlier replacements in place. | Stage all files on the settings volume first. Keep the originals through the final rename and roll back in reverse order on failure. A second disk failure during rollback retains the recovery folder and archive and tells the owner to keep both. |
| Restore completion | A restart immediately after success could show old title status. The restore also deleted an unrelated text file. | Publish status on disk before returning. Limit removal to recognized track files. Serialize restores with scans and other backups. |
| Notification destination | Waiting and failed messages followed an address change. Removing and reconnecting the same address could replay history. | Bind the queue to a saved destination revision and discard superseded work, including failed in-flight sends. |
| Title alerts | One film could trigger ready, review and failure alerts together. Retries still named recovered films. | Keep one outcome per library item. Rebuild failed batches from the remaining titles, even when recovery happened during the failed send. |
| Media outages | A recovered Plex outage was retried while Emby was offline. | Track the source and reason on each pending outage. |

## Verification

- Local Python 3.13 ran 91 passing tests, including the 25 new checks and 66 existing tests for subtitle files, sidecar ownership, split dialogue and playback timing.
- Seven additional local web tests required FastAPI or Starlette. The pull request checks run the full suite with the server dependencies installed.
- Reproduce the focused checks from the repository root with `python -m unittest discover -s tests -p "test_*recovery.py" -v`.
- Injected a failure at each of 19 file replacements in a test restore. All 19 preserved original file contents and allowed a successful retry with the correct undo archive. This exercise covers reported filesystem failures. It does not simulate sudden power loss.
- Exercised 180 delivery races across simulated Plex, Jellyfin and Emby sessions, 60 per source. The receiver got the final stop, pause or seek in each case. Eighty clock changes kept the latest 20 undo entries.
- Three synthetic 5,000-title batches each produced one correct summary. Median local enqueue time was 297 ms on the baseline and 4 ms with the changes, excluding network and disk I/O.
- A restore needs temporary space for the incoming files and the recovery archive on the settings volume. Keep a separate backup before upgrading.
- Physical players, live webhook providers, Unraid storage and production upgrades remain outside this simulation. The release version and deployment are unchanged.
