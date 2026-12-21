# Live Plex sessions and different cuts

On 0.4.23, four simulated live sessions with one rating key all received the first cut's 20-second cue. Two were watching an extended cut with the line at 40 seconds. The fourth had no dialogue track and should have received the original 10-second reference cue.

The watcher now maps the active Plex Media ID to its scanned position. The timing check, notes URL and upcoming notifications all use that position. The browser discards late responses after changing copies. Raw media IDs and paths stay out of the session response.

The same isolated test passed with the fix. It checked the four sets of upcoming cues, their notes URLs and dialogue fit, a switch without a seek, and a return to an unscoped session. Separate checks cover missing and duplicate IDs, a filtered optimized slot, explicit zero, reversed order and ambiguous selection. The browser walkthrough holds back the old copy's response until the new one is visible.

These tests use synthetic sessions. They do not require a running Plex server or access to anyone's media.

## First playback after a restart

With an empty in-memory library, the 0.4.24 session watcher selected notes before the first notes request completed the scan. The four-viewer replay again returned the 20-second cue for all copies on its first notification. Later polls recovered.

A live Plex report now starts the normal background library scan when needed. While reading, the browser shows a loading message and notifications wait. The next poll reads fresh playback state. It can choose the correct cut or observe a stop without replaying the earlier session.

In isolated tests a deliberately delayed first scan ran once across repeated polls. No notification escaped early. Continuing on the extended cut sent the 40-second note, switching to the short cut sent the 20-second note, and stopping produced no facts. Empty and offline libraries returned no fabricated notes. Existing warm-session tests also passed.
