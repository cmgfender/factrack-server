# Library jobs and Now playing

December 21, 2026 · Findings, repairs and local verification

## Library

- A change from no provider to a configured provider after preview was accepted. The server now compares the selected titles, media connection, show, repositories, provider, model and usage settings when the page submits its preview. A mismatch returns 409 before queueing. Clients that do not request a preview can still submit directly.
- A no-usage job waiting in the queue could become eligible for provider work and a Maximalist fill. A dedicated queue reason keeps the subtitle and saved-note checks, blocks generation and skips the follow-up fill. This applies when the provider is off or the remaining allowance is zero. Jobs that do allow provider use still follow the active limits as each starts.
- Repeated clicks could send two previews. A failed preview, scan or submission could leave a silent error. The page disables overlapping requests and preserves an explanation through library refreshes. It distinguishes a rejected request from a lost response after a possible write. There is no automatic resubmission.
- The completion message incorrectly promised provider work when none was allowed. The preview and acknowledgement now agree. Partial scans warn about stale titles. The empty library has a direct scan button.

## Settings and playback

- A phone screenshot cut off the selected note source. Shortened the choices in setup and Settings and kept the explanation of unchecked notes next to them.
- The screen picker and skipped-facts control lost keyboard focus on refresh. The clock now updates separately from the facts. Focus follows the same screen, and changing screens resets the skipped-facts disclosure. Announcements exclude ticking seconds. A refused request to keep the screen on gives a retry message.

## Results before submission

Both queue regressions failed on the previous behavior. All 21 targeted server checks passed after the fixes. The isolated page simulation improved from 2 of 13 to 13 of 13. Another 17 setup and Settings checks and 48 editor and playback checks passed. Playback passed 175 boundary checks and 25,000 simulated updates, including 12,114 rewinds and 5,414 replays.

The browser suite exercises failed and partial scans, a delayed preview, double clicks, cancellation, show names with punctuation, changed settings, lost responses, a reached monthly limit and unlimited usage. It also changes the order of two players while selecting by keyboard and pauses during history review. The hosted check results are linked from the pull request.

Tests used temporary libraries and simulated providers. They did not write to a live library or exercise a physical screen reader.
