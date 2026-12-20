# Switching media servers

December 20, 2026 · Factrack server 0.4.19

## Findings and fixes

| Reproduction on 0.4.18 | Change | Isolated retest |
| --- | --- | --- |
| Connect two Plex servers with the same library and title IDs. The second showed the first server's title and folder mapping. Its unrelated movie inherited a ready status with 12 notes. | Identify the connected server and keep separate item status and subtitle cache keys. Clear the previous index, library choices and paths when switching. | The new server starts with no choices. After selection its movie has no inherited status. Switching back recovers the original record. |
| Simulate a full disk when moving from folders to Plex. The old source was cleared before the new one was saved. | Save the entire change together and replace the in-memory index only after success. | HTTP 507 leaves the old folders configured in memory and after restart. |
| Select two Plex servers named Media. Both connections used the second sign-in. | Match the name and selected addresses, refusing ambiguous matches. | Both choices use their own credentials. Manual connection remains available. |
| Save an old library form after switching servers that reuse section IDs. | Check the connection that supplied the form and keep library choices out of general settings updates. | The old form gets HTTP 409 and the new folder mapping stays empty. |

## Checks

The 12 focused cases in [test_media_switch.py](../../../tests/test_media_switch.py) passed in an isolated container using the candidate modules and synthetic responses. They also cover Plex, Jellyfin and Emby reconnects, user changes for Jellyfin and Emby, a delayed scan, interrupted work, queue and subtitle refresh conflicts, recovery after a failed refresh, token renewal, address changes and unchanged saved notes.

Repeated the library selection checks for all three services, including timeouts, missing libraries, invalid selections, valid empty libraries, interrupted writes and successful retries. Checked malformed Plex responses and failed discovery. These passed. No production library was switched.

The [browser walkthrough](../../../tests/e2e/run_e2e.py) also checks the message and retry button after a busy server refuses to disconnect. The pull request and release workflows run the full suite, browser walkthrough and packaged image checks.

## Limits

Before this version Factrack did not record the server identity for each status. It associates existing records with the configured connection. When a server supplies no stable ID, recognition depends on the saved address. A previously mixed library may still need manual review. Existing subtitle files are left in place.
