# Live Plex sessions and different cuts

On 0.4.23, four simulated live sessions with one rating key all received the first cut's 20-second cue. Two were watching an extended cut with the line at 40 seconds. The fourth had no dialogue track and should have received the original 10-second reference cue.

The watcher now maps the active Plex Media ID to its scanned position. The timing check, notes URL and upcoming notifications all use that position. The browser discards late responses after changing copies. Raw media IDs and paths stay out of the session response.

The same isolated test passed with the fix. It checked the four sets of upcoming cues, their notes URLs and dialogue fit, a switch without a seek, and a return to an unscoped session. Separate checks cover missing and duplicate IDs, a filtered optimized slot, explicit zero, reversed order and ambiguous selection. The browser walkthrough holds back the old copy's response until the new one is visible.

These tests use synthetic sessions. They do not require a running Plex server or access to anyone's media.
