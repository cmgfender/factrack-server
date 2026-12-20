# Title count while the library loads

December 20, 2026 · Follow-up to 0.4.19

## What happened

Opening Settings during the first library scan showed **0 titles** with no error. A fresh request after the scan showed the expected count. Settings kept displaying the first answer until a reload. With a delayed scan on an isolated 0.4.19 server, the first request returned zero and the next returned one.

## Fix

The server records when a scan finishes, including a successful scan of an empty library. Settings shows **Reading titles…** while waiting for the initial scan, updates only the count when ready and describes a failed read separately. An editor stays open and keeps unsaved changes. Switching connections invalidates the previous count.

## Test results

- Reproduced the misleading count during a delayed request for the library, then verified the loading flag and completed count with the candidate code.
- Simulated populated, empty and unavailable libraries for Plex, Jellyfin, Emby and local folders. All 12 cases passed. Repeated reads during startup shared one scan.
- Added regression coverage for each server type and the period before library selection. The browser walkthrough edits a folder while the library is loading and checks the edit after the count refreshes.

The production title index was intact. The display issue required no changes to library selections, subtitle files or saved status.
