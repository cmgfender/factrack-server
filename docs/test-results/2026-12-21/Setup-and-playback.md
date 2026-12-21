# First visit and playback checks, 21 December 2026

## Playback

- A player handoff could keep the previous screen’s clock when the server reused a session and reported the same title and position. The test transferred playback at 45 seconds after 12 seconds without progress. Changing the device now starts at 45 seconds with a fresh report. Renaming the same player leaves the clock alone.
- Resolving two copies took four simulated seconds. The answer still said 10 seconds on the playing screen. It now says 14 seconds, while a paused screen stays at 15. Lookups are shared per copy and run outside the lock.
- Seeking to 93 seconds during a lookup returned 10 seconds. Now the server reads the latest visible sessions after the lookup. Tests also change profiles, stop, start a library scan and change editions during that window. An edition that just appeared waits for its own timing status.
- When two players had no device identifiers, selecting Living room returned to the picker. The page now follows the selected session and remembers only an unambiguous device. A different session on the same movie starts its own playback history. The notes response takes precedence over cached timing status. An unverified match no longer claims subtitles are missing.

## Setup

- The long folder path on step two pushed a 320-pixel frame to 494 pixels. The path and controls now wrap. All five steps fit in the available 305 pixels beside the scrollbar. The phone view shows the step number and the final page explains that trying a title is optional.
- With focus on Heat, a delayed community list announced one match while showing none. The selected row now keeps its place and keyboard focus, shows the community and 61 notes, and offers the No usage action. Community-only requests always use the restricted community route.
- Ready titles offered to request notes again. They now open the existing preview. A queued title checks progress, an unidentified title explains how to fix the match, and an empty library has different guidance from an unsuccessful search. Repeated clicks during the same request are ignored. Removed unverified accuracy and price claims from provider choices.

## Retest

The three initial playback regressions failed before the fix and passed afterward. All 46 playback cases in that first retest passed. Three more cover changes to profile, scan state and edition. A separate playback sweep passed 180 scenarios and 180,090 clock samples.

The isolated browser replay used a temporary media folder, a delayed community listing and two simulated sessions for the same movie. Selecting Living room showed the second scene at 0:58. The first scene stayed in the skipped section. No jobs ran on the real server. Browser regression coverage includes shared device IDs, a focused match, a double click, a saved preview and narrow screens.
