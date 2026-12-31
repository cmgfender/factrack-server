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
