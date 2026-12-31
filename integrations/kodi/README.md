# Factrack for Kodi

See how a stunt was filmed or where a scene was shot while you watch. Factrack shows a short card over the video. You can keep your usual dialogue subtitles on. Cards hide on pause, while you use playback controls and during fast-forward or rewind. When you resume, Kodi’s clock determines which fact belongs on screen.

**You can start with just Kodi.** Community facts are free. A Factrack Server is optional.

## Open Factrack in Kodi

**The browser is in the 0.2.0 preview.** The published 0.1.1 ZIP shows cards automatically. It has no home screen. For the preview, use `service.factrack-0.2.0.zip` built from this branch or download the **kodi-installer** artifact from its successful [Kodi playback run](https://github.com/cmgfender/factrack-server/pull/161/checks). Unzip the GitHub artifact once. Keep the inner add-on ZIP intact.

1. Install the add-on ZIP using the steps below. Open **Add-ons → Video add-ons → Factrack**. You can also find it under **Program add-ons** on the default skin.
2. Choose **Try a card** for a short offline tour. Move up and down to change cards, press **OK** to read in full and use **Back** to return to the previous selection.
3. Open **My Kodi library** for movies and episodes that have facts in the selected catalog. Choose a title and **Play in Kodi** to start a matching copy. If you have multiple copies, choose one. Factrack asks before replacing active playback.
4. Browse **Movies** or **TV shows → show → season → episode**. **Search** also accepts a show name with an episode code such as `Breaking Bad S01E01`, `S1E1` or `1x01` or an IMDb ID. **Browse timeline** reveals facts in scene order. Select a fact to read its full text, source names and available web addresses. Times are reference times. Automatic cards can move to match the cut you play.
5. Set **Fact sources** to **Community** for the public catalog or **My server** for the combined tracks available from your configured server. Select **Refresh catalog** after a library scan. Changing the browsing source does not rewrite playback settings.

The catalog counts all available facts. The timeline uses the selected frequency, English track and spoiler preference. A movie can have fewer visible facts than its catalog count. Facts can describe later scenes even when marked spoilers are hidden.

**Two films with the same name?** In My Kodi library, Factrack shows the year when Kodi supplies one. If the year is missing or identical, use the ID next to the title. Search also accepts the IMDb ID.

**No Play button?** Factrack supplies the facts. Video comes from Kodi. Play appears for a matching IMDb ID in the Kodi video library. Episodes also need a matching parent show, season and episode. A show alone does not make all its episodes playable. A file outside your library can still show cards when opened normally.

## Install or update

1. For the published version, download [the Kodi add-on ZIP](https://github.com/cmgfender/factrack-server/releases/download/kodi-v0.1.1/service.factrack-0.1.1.zip) on the device running Kodi, or copy it to a location Kodi can browse. Keep it zipped. Use the file named `service.factrack-0.1.1.zip` under **Assets**.
2. In Kodi, open **Settings → Add-ons → Install from zip file**. If Kodi prompts for **Unknown sources**, allow it only for a ZIP you trust and return to the installer.
3. Select the ZIP. Wait for Kodi’s installation confirmation. You can turn **Unknown sources** back off.
4. For 0.1.1, open **My add-ons → Services → Factrack** and choose **Configure**. In the 0.2.0 preview, open **Factrack → Settings**. Automatic cards work even if you never open the browser.

To update an earlier installation, select the new ZIP the same way. All versions use `service.factrack`. Updating the server container alone does not update the Kodi add-on.

## Try a movie

1. Pick a movie with community facts that Kodi has matched in your library. For example, if you own *The Matrix* (1999), try that title.
2. Play full screen with your normal dialogue subtitles or with subtitles off. Leave the add-on set to **Medium** for this example.
3. Try the scene around **3 minutes 30 seconds** in *The Matrix*. The exact time depends on the cut, subtitles and current community track. You can also choose **Heavy** to see more facts.
4. Pause while a card is visible. Resume to see it again, then skip ahead. Only a fact scheduled for the current scene should appear.

A quiet opening is normal. Coverage varies and some titles have no facts yet.

## Connect your own server

Open **Factrack → Settings → Your Factrack server** in the preview or **My add-ons → Services → Factrack → Configure → Your Factrack server** on 0.1.1. Enter the address you use to open Factrack from another device on the same network, for example `http://192.168.1.20:8642`. Save with **OK**. A host and port also work. Use the address of the machine running Factrack. On a separate TV, `localhost` refers to the TV.

With an address saved, the add-on asks your server for a combined track. If the server is unreachable or has no track, it can fall back to the community. Clear the field to use only the community.

**Server tracks without an IMDb ID** can also match an explicit TMDB movie or series ID, or a TVDB series ID, supplied by Kodi. The server must use that same identifier for the track. For an episode, the ID must belong to the parent show. Factrack tries the existing IMDb match first, ignores numbers without a provider, and keeps these additional lookups on the configured server.

## Choose how facts appear

| Setting | What it does |
| --- | --- |
| Show facts while watching | Turn cards on or off. |
| How many facts | Light leaves long gaps. Medium is the default. Heavy shows more of the available facts. |
| Show facts that give away what happens later | Off by default. Turn it on to include notes marked as spoilers. |
| Where on screen | Top by default. Choose Bottom if your player shows dialogue at the top. |

**Already using Factrack subtitles?** When Kodi reports an active Factrack track, the add-on hides its cards to avoid doubling up. Select an ordinary dialogue track or disable subtitles to return to cards. The add-on does not write or switch subtitle files.

## When a catalog is unavailable

If a server request is slow, cancel it and choose **Fact sources → Community**. If the new source fails, Factrack keeps the previous catalog and tells you which one failed. Once the server is back, choose **My server** again. If Kodi cannot read its local library, you can still read a movie or episode timeline and retry the library check from the title screen.

## When a card is missing

| Symptom | What to check |
| --- | --- |
| No cards on any movie | Verify the service is enabled and **Show facts while watching** is on. Exit menus, resume playback and check the selected subtitle track. |
| One movie works and another does not | Check Kodi’s movie match and IMDb ID. A title name alone is too ambiguous. For local files, a tag such as `Film (1999) {imdb-tt0133093}.mkv` or an IMDb ID in the movie’s own `.nfo` can supply the match. |
| Episodes do not match | Check the show’s IMDb ID and the season and episode numbers. For files outside the library, try `Show {imdb-tt0903747}/Season 01/S01E01.mkv`, or a `tvshow.nfo` in the show folder. |
| A stream has no facts | The playback provider must give Kodi usable IDs. For an episode, the series ID and episode numbers are needed. A stream address alone is insufficient. |
| Facts arrive early or late | For local, SMB or NFS files, place a matching dialogue file beside the video. For `Film.mkv`, use `Film.en.srt` or `Film.en.vtt`. For a second cut like `Film.Extended.mkv`, name its subtitles `Film.Extended.en.srt`. Factrack reads UTF-8, UTF-16, UTF-32 and Windows-1252. It skips forced, commentary, lyrics-only and Factrack tracks. If a file is unreadable or its dialogue and timing don’t match the facts, it tries the next file. If a few shared lines would hide half or more of the cards, it checks for a stronger dialogue match before accepting that timing. It checks up to three files per video to limit reads on network shares. Embedded subtitles are not used for timing. Without dialogue, the add-on uses the available runtime and reference timing. |
| Text looks different on another skin | The default Estuary skin is the reference layout. Try it to rule out font or positioning differences. |

## Privacy

Search terms and library matching stay on the Kodi device. The preview downloads the selected catalog when you browse it. Opening a timeline or playing a title sends title identifiers, season and episode when applicable, and track preferences to the source it queries. Community lookups go to GitHub. With a server configured, community fallback can still contact GitHub. The video, local paths and subtitle contents stay on your device. Kodi stores your settings, including your server address. Keep passwords and tokens out of that field.

## Build and verify

From the repository root run `bash integrations/kodi/build.sh`. The ZIP uses this checkout’s Python client. You can also pass a local SDK file as the first argument. Run `python -m pytest tests/test_kodi_addon.py tests/test_kodi_playback.py tests/test_kodi_browser.py` for the automated checks. The [Kodi playback workflow](../../.github/workflows/kodi.yml) opens the packaged add-on in a disposable Kodi profile on a virtual display. It checks the text actually shown on screen during navigation and playback.

The upgrade check runs the published 0.1.1 ZIP, replaces its add-on files with the new ZIP and relaunches Kodi against the same profile. It checks saved settings, startup, focus and clean shutdown on Debian 12 and 13. A second profile opens Kodi’s ZIP picker for both versions in one session, checks that the browser opens with the saved settings, then re-enables cards and verifies the picture during playback without restarting Kodi.

**Ubuntu 24.04 with Kodi 20.5** passed playback, but Kodi hung while shutting down Python even in the [control profile without Factrack](https://github.com/cmgfender/factrack-server/actions/runs/53033997721). Clean exit on that combination remains unverified. A manual workflow run includes the shutdown diagnostic.
