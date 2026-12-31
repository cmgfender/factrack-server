# Factrack for Kodi 0.2.0 checks

## Public baseline

The published 0.1.1 installer has SHA-256 `334c6b17881edaf0e86080b57261eb3077ffb29b172a40a4569dfe908fe529a0`. GitHub showed the same digest as the tested ZIP. The tag points to server commit `46279dd2`, which contains the earlier 0.1.0 source. The [setup link](https://github.com/cmgfender/factrack-server/blob/730d7f5c9b127dd1f062d345ef61f9291f4f5d8f/integrations/kodi/README.md) now points at the tested 0.1.1 commit. Restored Server 0.8.1 as Latest after the separate Kodi release took that label. Neither the tag nor the installed ZIP changed.

## Browser and playback

- The 0.1.1 service offered no way to open a catalog. Keep the existing service, preferences and ID and add an interactive script, local search and a sample tour.
- A catalog can contain episodes that a user does not have. Only offer Play after matching the parent series, season and episode or an exact movie ID. Keep server and community catalogs distinct. Opening a movie from the browser uses the local Kodi database ID.
- The [first walkthrough](https://github.com/cmgfender/factrack-server/actions/runs/53025800441) drew an empty list. Registering a window view alone [still left the list empty](https://github.com/cmgfender/factrack-server/actions/runs/53026111417). Use the skin’s list control directly for item binding, selection, focus and restoration.

## Local checks

- Parsed 825 of 825 community catalog rows on December 31. There were 653 movies and 172 episodes across 62 shows. Processed saved community bundles for The Matrix, The Dark Knight and Breaking Bad S01E01 through the ZIP at light, medium and heavy. All nine timelines were nonempty with marked spoilers excluded.
- Compared the installer to the public baseline. Of the original files, only the manifest changed. The service, subtitle logic, settings and SDK matched byte for byte.
- The native walkthrough uses an isolated Linux profile, generated clips and a local fixture server. Its synthetic title names and example cards are test fixtures. No live library, server, user profile or viewing history is required.

## Rendered screen review

- The [first complete navigation run](https://github.com/cmgfender/factrack-server/actions/runs/53026354528) opened both timelines and launched the matched test movie. Full-screen OCR missed three dark labels on the coral highlight. The original 1280 × 720 PNGs showed all three. A separate high-contrast read of the selected row recovered all seven expected selection labels locally. The walkthrough now verifies the actual selected label on these pages and the facts in the preview on the other pages.
- List and title labels sat above the center of their frames. Centered the labels, chose Estuary’s title fonts and added human-readable timeline categories. The browser keeps the full note available through OK even when the preview is shortened.
- All 19 local playback and 15 browser tests passed. The package check includes the launch script, skin and required textures. The native walkthrough checks the Kodi library match, episode navigation, offline demo, local movie launch, seek, pause, resume, subtitle handoff, HTTP clip and bottom card placement. See the PR for the final run links.

- A [follow-up walkthrough](https://github.com/cmgfender/factrack-server/actions/runs/53026881338) showed that the old page could still report focus before the new rows appeared. The next press of OK could land on an unfocused list. Wait for the new row count with a short upper bound and restore list focus on every transition. The added regression checks entry and return even when the old control reports focus.

- The [full remote and playback walkthrough](https://github.com/cmgfender/factrack-server/actions/runs/53027163577) passed in Kodi 20.5 on Linux. The log still recorded 20 focus errors. Kodi tried to focus its default control while that list had no rows. Leave the default control unset, create rows before clearing the old page, and preserve the explicit focus after binding. Extend the walkthrough to cover the on-screen search keyboard, source selector and add-on settings.

## Search, recovery and upgrade

- The [previous run](https://github.com/cmgfender/factrack-server/actions/runs/53027616180) passed the mixed-case search, sources, settings, library, focus and playback checks with zero focus errors. The corresponding repository run passed 2,075 tests and 64 end-to-end checks.
- The earlier 172-episode sample returned the right episode for only four searches combining a series name with a code. The episode title sat between those strings, and prefix matching confused episode 1 with episodes 10 through 19. Parse the pair numerically and match the show separately. All 516 queries returned exactly the right entry across three formats.
- A failed source switch blamed the previous source. Show the attempted source and keep the current list until a successful load. A cancelled slow request could block the next selection. Permit one replacement while the previous read drains, with independent result storage and a limit of two readers.
- A malformed row could prevent every local match. Validate IDs and skip inconsistent rows. A library API error previously looked like a missing video or a network failure. Keep the timeline accessible and offer a local retry.
- Repeated Back and OK events could reach an already closed browser. Guard against empty navigation state.
- The expanded native walkthrough exercises a 503 response followed by recovery, 1,002 movies, page jumps, exact position restoration, an episode search and a catalog refresh. The upgrade check runs the checksum-verified 0.1.1 package in a separate disposable profile, exits Kodi, overlays the new add-on files and restarts against the same settings. This checks profile preservation separately from the interactive ZIP picker.

- Rechecked the updated catalog with 653 movies and 177 episodes. All 531 show and episode queries matched. A separate server test reproduced two spoiler errors. Opting in could inherit the server default and opting out could still show a returned spoiler. Send both choices explicitly and apply the local preference again to returned notes in both playback and timeline. All 21 playback and 23 browser checks passed locally.
- [The first expanded walkthrough](https://github.com/cmgfender/factrack-server/actions/runs/53031537472) showed the outage correctly, but the driver expected a closed dialog to return zero. Kodi returned 9999. Check the idle state before pressing OK. The old profile crashed during shutdown and the upgraded one kept its settings but timed out during shutdown. Both logs reported no audio device. Run with a virtual PulseAudio sink, quit from the keyboard after the script returns, and require a clean exit for each version. Run the community captures in their own profile.

## Alternate cuts, runtime compatibility and subtitle handoff

- In [Kodi 20.5](https://github.com/cmgfender/factrack-server/actions/runs/53032343470), the outage recovery, 1,002 movie list, exact position restoration, search, settings, source refresh, playback and community captures passed. A virtual audio device resolved the repeated audio errors. The unmodified 0.1.1 package still exited with status 139 before loading 0.2.0. Capture native call stacks and compare against the same driver in an empty profile.
- On a shorter cut, an unrelated subtitle file brought back a card for a deleted scene and left another card five minutes late. Reproduced with server and community tracks. Pass the runtime to subtitle matching for both sources. Verify that a confident line match still takes precedence. All four combinations of source and missing or unrelated dialogue now return only the surviving card at 02:11.
- On Python 3.9.6, a single note matching a nearby subtitle line raised a TypeError because the binary search used a newer Python argument. Use the same sorted start times the matcher already computed for both lookups. The new example aligns at 13 seconds. All 24 playback tests and 23 browser tests passed on both Python 3.9.6 and 3.13.1. The packaged client read 830 catalog entries and nine timelines across three titles.
- Extended the native test to switch between Factrack and ordinary dialogue subtitles, rewind to an earlier fact, then disable and enable cards without stopping the movie.

## Episode playback and recovery

- The [extended playback run](https://github.com/cmgfender/factrack-server/actions/runs/53033095389) passed the playback steps including live card changes, ordinary subtitles, rewind and automatic suppression of duplicate Factrack subtitles. The two Python runtimes also passed 91 reference cases each from the packaged ZIP. These covered 15 timing scenarios, 13 cuts, 51 file identifications, 10 timestamp maps and two combined subtitle examples.
- All 830 current titles matched the correct copy with 130,000 unrelated library rows. Checked search and metadata across local, SMB, web and plugin paths. With incomplete metadata, a stale filename could still override the season and episode in Kodi. Keep Kodi’s episode numbers and use the show folder or tvshow.nfo for missing show IDs. Never treat a single episode’s own IMDb ID as the series. Explicit episode zero now works and a tagged movie cannot fall through to a TV episode.
- An incomplete HTTP response could prevent automatic playback from trying the community fallback. Handle HTTP protocol errors in playback while keeping explicit browsing on its selected source.
- A queued OK after starting a title could issue Player.Open twice. Clear the navigation stack on successful launch. The regression test now records a single playback request. Repeated the 27 playback and 24 browser tests on Python 3.9.6 and 3.13.1. All passed.

- The same diagnostic run reached the final display reset after Kodi logged that it stopped, then hung for 30 seconds in all three profiles, including the empty control with no Factrack installed. The upgraded settings, enabled service and browser focus checks ran before the hang. Retain the clean-exit requirement, request a call stack on timeout, try the upgrade windowed, and check the same installer under Debian 13. Test Kodi database playback with an untagged episode file and distinct series and episode IDs.

## Duplicate names, direct community access and catalog coverage

- The [Ubuntu playback check](https://github.com/cmgfender/factrack-server/actions/runs/53033997721) played an untagged file via the Kodi library and verified the card for its parent show. Separate upgrade results are below. The [earlier full server suite](https://github.com/cmgfender/factrack-server/actions/runs/53032343596) passed 2,085 tests and 64 browser checks.
- The catalog contains eight pairs of movies with the same title. Both Scrooge entries even had one fact each. Show the Kodi year when an exact local match supplies it, otherwise distinguish remakes by catalog ID. Keep distinct IDs for duplicate years. Selecting the 1951 version opened its own database ID when the 1970 film came first in Kodi’s response.
- 27 playback and 26 browser checks passed locally on Python 3.9.6 and 3.13.1. Replayed six incomplete or malformed responses through the HTTP reader. Each picked the expected community track once.
- Rechecked [the updated catalog](https://github.com/cmgfender/factrack/blob/268673b6dc6c2a7b6be20120c1fe8d69a2602fcd/index.json) with 653 movies, 179 episodes and 35,883 notes. All 832 matches and 537 episode queries passed. For 32 sampled tracks with 1,330 notes, all 13,832 boundary assertions passed. All 21 prebuilt tracks sampled matched the corresponding timeline order, wording and timestamps. No blank text, missing source names or cards beyond seven wrapped lines in this sample. These checks do not establish factual accuracy.

- [Native stacks and profile comparison](https://github.com/cmgfender/factrack-server/actions/runs/53033997721) corrected the initial display diagnosis. Ubuntu 24.04 with Kodi 20.5 and Python 3.12 hung in Py_FinalizeEx from XBPython’s destructor in all three windowed runs, including the script-only control without Factrack. The prior 0.1.1 segmentation fault was not reproduced under the debugger and remains unexplained. Debian 13 with Kodi 21.2 exited cleanly in all three profiles, preserved the settings, opened the browser and started one service. Keep the failing Ubuntu shutdown reproducer on manual workflow runs. Require playback on Ubuntu and strict exit checks on both Debian 12 and 13 on every PR. A passing PR does not establish clean shutdown on Ubuntu 24.04.
- For the screenshot check, run a fresh Kodi profile with no Factrack Server address. Read the actual Community catalog and medium Matrix timeline, then request the heavy Plan 9 track and check the rendered text over a silent clip of the [cockpit frame](https://commons.wikimedia.org/wiki/File:Boom_mike.png).

## Verified standalone build and installer testing

- [The packaged run](https://github.com/cmgfender/factrack-server/actions/runs/53035104907) passed with SHA-256 `cb2b18ef4285d0994dbb8a9f947a080eeca2955a94d28c04044448c63f939c5d`. The same ZIP was built locally. A fresh profile used Community with the server field empty. Kodi showed the Matrix casting note at 10:16 on Medium and the boom mic fact in Plan 9 on Heavy. The temporary test server received no requests from this profile.
- Verified 2,090 simulated navigation actions across all 832 entries. All 1,330 sampled notes kept their complete wording and credit when opened, including 151 shortened previews. In 120 simulated bursts with 10,459 playback starts, two lookups at most ran at once. No old result took over and all workers finished.
- Kodi 20.1 on Debian 12 and 21.2 on Debian 13 both passed the control, 0.1.1 startup, upgrade, saved settings, focus and clean shutdown checks. Each of the five setting names, types and defaults stayed the same. The native picker test now exercises both ZIPs back to back in a separate temporary profile.
