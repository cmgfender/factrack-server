# Jellyfin and Emby integration checks for Factrack Server 0.7.1

The starting point was server review commit `10d578b3`. All network traffic in the local tests went to simulated servers. The server adapters, notes API and web interface are in scope. No media server, plugin, mobile app or player was deployed.

## Findings and changes

| What a viewer could experience | Cause and fix |
| --- | --- |
| A film played the wrong cut's facts, especially when two people played different versions. | Playback lost the active source ID. Resolve it against the scanned media sources and pass the selected copy through the timing check, notes URL and upcoming facts. A cut change refreshes the schedule even at the same position. |
| Missing or split files shifted version selection. | Keep each scanned source's original slot. Check the whole selected stack before fitting. Explicit requests for missing versions return 404. Requests without a version retain the first available copy as their default. |
| A paused alternate cut could have its Jellyfin subtitles changed during playback. | Check the playing item, active source, known parts and paths before allowing a track change. Clear cached sessions when changing libraries or restoring. |
| A library appeared truncated or an old scan could be replaced by one page. | Follow full pages even when the count is absent. Reject repeated or prematurely empty pages so the previous successful index stays available. |
| Specials and multi-episode files were missing matches. | Normalize the two forms of Jellyfin GUIDs when joining episodes to series and handling library IDs. Keep Emby IDs distinct. Ignore out-of-range provider IDs so a valid secondary match can be used. |
| Facts followed a commentary track, forced captions or another Factrack export. | Check the subtitle name, display label and filename. Reject invalid stream indexes. A removed download returning 404 or 410 falls through to the next eligible subtitle of the same copy. |
| The first arrival in an empty library was missed, or a temporary error hid a replacement title. | Distinguish a confirmed empty scan from startup. Keep the last successful scan position on error and retry missing IDs. |
| A delayed event from a previous server could cause work on the next one. | Bind the batch to the active connection and recheck automatic processing at delivery. End the previous playback stream when the connection changes. |
| An unexpected sessions response looked like a stop. | Treat a wrong response shape as a failed read. Only a confirmed empty list ends playback. During the initial version lookup the web page identifies the correct media server. |
| A selected Jellyfin library appeared unchecked or empty after its ID changed format. | Resolve the saved selection, Settings and the first arrival check by GUID identity. Use the server’s original spelling for requests. Keep Emby IDs exact. |
| A page with one valid title and a missing, malformed or duplicate ID passed the count check. | Require one distinct usable ID per row. Incomplete reads now preserve the previous index even when the reported count matches. |

## Verification

- All eight original adapter regression tests failed on the starting code and passed after the fixes. Fourteen adapter tests and 93 previous local checks passed together.
- Tested the library polling logic separately with each provider. Both missed-arrival scenarios failed before the change and passed afterward. A first library scan remained a baseline.
- Loaded 15,005 synthetic movies across 31 pages per run. Both servers returned all titles with and without a total count. The checks also resolved 31 alternate sources in each run.
- Simultaneous playback fixtures returned the first fact at 20 seconds for one copy and 40 seconds for another. Changing the cut while playback stayed at zero updated the schedule. Removing a file from a split film did not renumber another cut.
- On `614fe886`, a saved compact Jellyfin library ID and a dashed ID from Views produced zero titles and an unchecked library. The scan and selection now both return the one expected title. Emby still treats these IDs as different. Both providers rejected all five damaged page fixtures that they had accepted on that commit.
- Tested three tiny FFmpeg-generated MKV files with simulated HTTP responses for each provider. A one-second cue from the second file appeared at four seconds after a three-second first part. The alternate edition retained its own one-second cue. Both adapters skipped a withdrawn subtitle (410), and a second read reused all three successful downloads independently.
- Run `pytest -q tests/test_jellyfin_emby.py tests/test_jellyfin_emby_web.py tests/test_edition_fit.py` for the focused adapter, HTTP and playback checks.
- Physical Jellyfin and Emby installations remain unverified. Before releasing, try two cuts on real players and confirm track selection across pause, resume and a seek. Clients that provide no usable version information can still fall back to default timing.
