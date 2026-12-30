# Library arrivals and imports for Factrack Server 0.8.1

Reproduced on `948c6e6a` (0.8.0) with disposable media folders and simulated responses. No production library was read or edited.

| Problem | Reproduction and fix |
| --- | --- |
| Sonarr assigned one show's ID to two different series. | Put `Season 01/S01E01.mkv` under both Alpha and Beta. One event for Alpha previously saved the same TVDB ID for both. Match the longest unique path suffix across mounts and require the reported show folder when present. Keep simultaneous hints for both shows. |
| A missing show or an ambiguous movie received the wrong match. | Remove Alpha or use two indistinguishable movie paths. Leave ambiguous files to normal matching. A longer suffix can disambiguate a Windows path on a different mount. |
| A correction vanished during a scan or after a disk error. | Retire only the exact hint that was read and only after saving its result. Keep newer corrections for the next pass. |
| An old import or failure crossed a library change. | Scope pending work to its connection, clear hints after a successful restore or change, and check both the connection and the current item again before queuing. Keep hints on failed restores. |
| The first movie in an empty Plex library was missed. | Record a successful empty read of a selected library separately from startup. |
| Replacing a film and opening the library before the next poll hid the arrival. | Compare the prior keys even when provider counts and timestamps are unchanged. Reuse the already refreshed index. Reproduced with Plex, Jellyfin and Emby. |
| A Bazarr download woke unrelated series, or the wrong show consumed a Sonarr hint. | Keep the full reported path until the worker sees a unique file. Use the same path selection for folder jobs and server refreshes. Acknowledge only the path that was queued. Wait for the series folder when only the season and episode names agree. |
| A second download to the same path disappeared. | Number arrivals so acknowledging an earlier look cannot consume a later event for that path. |
| A scan queued titles after automatic processing was disabled. | Recheck settings after the slow read. |
| A storage regression test depended on disk speed. | Check the in-memory value immediately after the rejected write. Explicitly flush batched single saves before verifying a restart, as the lookup worker does. |

## Checks

- Eight folder identity tests and six library watcher tests reproduced failures on 0.8.0. The local watcher harness ran the production functions directly without the HTTP layer.
- All ten folder checks, ten new watcher checks and six existing Jellyfin and Emby watcher cases passed locally.
- An isolated import of 5,000 differently named shows with the same episode filename kept all 5,000 TVDB assignments distinct. The check used the webhook parser, arrival queue and matching code.
- Four additional queue checks failed with the initial matching patch and passed after carrying the path into the worker. Split 5,000 Bazarr events across two reads with half the library initially missing. Exactly 2,500 events were acknowledged each time. This tested the same filename under 5,000 different show folders.
- The first full run of the revised scheduler timed out. The retry caught a webhook fixture that expected the worker to receive only the normalized folder and filename. It now asserts the full path and metadata as well as the normalized name. The webhook response and event-filter checks are unchanged.
- Run `python -m pytest -q tests/test_import_identity.py tests/test_library_arrival_races.py tests/test_arrivals.py tests/test_arrivals_apps.py tests/test_folder_webhook.py tests/test_known_at_last.py tests/test_server_recovery.py` to include the HTTP routes and delayed worker.

Previously saved matches are not automatically erased. Check any known wrong matches using Fix match or send a fresh corrected import event.
