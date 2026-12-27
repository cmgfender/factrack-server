# Factrack Server interface review

26 December 2026 · 0.6.1 · `47207341` · Baseline findings and fixes for 0.7.0

This review used disposable instances and synthetic libraries. No production setting, media file or shipped code changed. The screen captures use Chromium. WebKit repeated the interaction checks. These are desktop browser engines at mobile and desktop widths, not physical devices.

## Verification on the review branch

The [follow-up run](https://github.com/cmgfender/factrack-server/actions/runs/52027695248) passed both new server tests and the Chromium and WebKit walkthroughs. The original observations below describe 0.6.1.

- **1** Expansion, remembered state and both stages of a show request use the library and available series ID. The same example now previews one title and names TV. A changed series or library invalidates confirmation.
- **2–3** Settings measures the header, scrolls again when the form settles and opens Community facts directly. At 390 px the Amount selector now starts 41 px below the header. At 320 px the Facts heading clears it by 29 px.
- **4–5** Phone search moved up, counts and tips take less room, and the global tip disappears during search. The first action at 390 px moved from y=859 to y=658 in Chromium and y=659 in WebKit. At 360 px it now fits fully within 800 px. At 320 px a short scroll can still be necessary.
- **6–8** A selected collection now says “Listed by” and explains which collections will be checked. Library buttons keep focus after navigation and refresh. The phone Update button is 44 px high. Field borders are stronger.
- **9–10** Failed loads clear the initial placeholders, offer a retry and distinguish stale results. Plain folders offer subtitle guidance without a pairing prompt.
- **11** The optional Webhook instructions now supply the two-field JSON template. A receiver test verifies a templated, hyphenated Jellyfin ID reaches the expected queue entry. The third-party plugin itself was not installed in this test.

The [full walkthrough](https://github.com/cmgfender/factrack-server/actions/runs/52027698995) initially stopped at a selector for the former TV tab. The test now activates the library button with Enter and verifies both the pressed state and retained focus before continuing the search and history checks.

## Original observations · Library scope and settings

1. **A show can reach across libraries.** Add one episode of The Crossing to TV and another to TV 4K. In Everything, expand the first group. Its one-episode heading contains two rows. Select TV and click Get facts for this show. The preview says two titles. We canceled the preview. The UI keys open groups and matches episodes by name alone and sends only `show` to `run-missing`. Use a library and stable series ID throughout expansion, remembered state, preview and confirmation. Show the library and episode count in the dialog. Test remakes, renamed libraries and search subsets too. See `library.html` lines 182–203, 359–365 and 493–511, plus `web/app.py` lines 1195–1218.
2. **Playback settings can land behind the header.** Follow Change playback settings from a title to `#amount`, then reload. At 390 px both engines placed the selector 63 px above the bottom of the sticky header. At 320 and 360 px, tapping Facts in Settings put the heading 6 px into the header. Use the measured header height as a scroll offset on every target. Resolve the initial hash after settings and update notices finish laying out. Check every anchor with release notes open and dismissed. See `title.html` line 302 and `app.css` lines 416–438.
3. **Community help stops one click early.** On a catalog failure, Community settings links to `#advanced`. Both engines left the disclosure closed. Give Community facts a direct anchor, open its parent, then focus its heading and expose the connection test. See `library.html` line 277 and `settings.html` line 179.

## Library and navigation

4. **The first visit pushes actions off small screens.** With two communities, one ready title and two TV libraries, the first row action began at y=996, 900 and 859 for widths 320, 360 and 390 with height 844. At 390, dismissing the tip moved it to y=646. Put search before counts, shorten the tip to a single linked sentence and keep a visible path to How to watch. Aim for a complete actionable row without scrolling at 360 × 800.
5. **A search can contradict the top of the page.** Search for Night Shift. The result has zero ready titles, but the global message says facts are ready to watch. Derive the next step from visible results or hide it during search. See `library.html` lines 283–315.
6. **The community filter looks like a source choice.** Choosing Film Society leaves both sources beside the result. Get facts requests `community=true`, without a community ID. This is a discovery filter. Label it “Listed by” and say that Get facts checks enabled collections in Settings order. Keep separate source control explicit if introduced. See `library.html` lines 229–240 and 343–348.
7. **Keyboard position disappears.** Press Enter on TV. The new tab lacks aria-selected and focus returns to the body. Refresh with a count focused and that focus is also lost. Keep focused buttons mounted, restore stable row keys across polling and use full tab semantics or native pressed buttons. See `library.html` lines 250–258, 308–310 and 377–419.
8. **Small secondary actions blend into their panels.** Update is 31.5 CSS px high. The light input fill against a white panel measures 1.15 to 1 and the dark fill 1.09 to 1. Make frequent actions about 44 px high on phones and strengthen field outlines. Keep the text palette. Primary button text measures 4.69 to 1 in light and 6.62 to 1 in dark. These are spot checks of CSS colors.

## Recovery and playback

9. **A failed first load still looks busy.** Return HTTP 503 to the initial items request. The error appears alongside Loading, Checking community catalogs and Reading your library. Replace initial skeletons with one retry status and a Try again control. For a refresh failure, keep the last good rows and show their age. Preserve the automatic retry. See `library.html` lines 395–410.
10. **Plain folders offer phone pairing that cannot work.** Settings shows pairing instructions and then says there is no player to follow. Hide the instructions with the code button when devices are unavailable. Link to subtitle playback instead. Keep the normal paused display, which held a fact at 1:02 and showed the next time as 2:00. See `settings.html` lines 114–130.
11. **The optional Jellyfin Webhook instructions omit the payload.** A new Generic destination has an empty template and Send All Properties off. Item Added alone gives Factrack no item ID. Document a narrow JSON template and verify delivery with an actual queued item. This is separate from a manual subtitle provider. The existing webhook test covers an invalid key and an Emby test notification. See `settings.html` lines 409–412, `web/app.py` lines 2311–2342 and [Jellyfin Webhook v22 defaults](https://github.com/jellyfin/jellyfin-plugin-webhook/blob/v22/Jellyfin.Plugin.Webhook/Configuration/Web/config.js). This finding is from source review.

## Checks

- [Browser observations](https://github.com/cmgfender/factrack-server/actions/runs/52025477737) and [expanded run](https://github.com/cmgfender/factrack-server/actions/runs/52025672139) completed. Success means the probes ran. The branch fixes and retests are recorded above.
- Chromium 161 and WebKit 27.2 checked the Library and Settings at 320, 360, 390, 768 and 1280 CSS px. No page-level horizontal overflow in those cases. Setup, title details, Now playing, a folder-only library, empty/error states and How to watch were also sampled.
- [Existing release tests](https://github.com/cmgfender/factrack-server/actions/runs/51347276121) had passed 1,006 tests, 10 subtests and 60 walkthrough checks before this review.
