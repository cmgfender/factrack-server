# Factrack for Kodi

See how a stunt was filmed or where a scene was shot while you watch. Factrack shows a short card over the video. You can keep your usual dialogue subtitles on. It follows Kodi’s clock, so cards hide on pause and follow you when you rewind or skip ahead.

**You can start with just Kodi.** Community facts are free. A Factrack Server is optional.

## Install or update

1. Download [the Kodi add-on ZIP](https://github.com/cmgfender/factrack-server/releases/download/kodi-v0.1.1/service.factrack-0.1.1.zip) on the device running Kodi, or copy it to a location Kodi can browse. Keep it zipped. Use the file named `service.factrack-0.1.1.zip` under **Assets**.
2. In Kodi, open **Settings → Add-ons → Install from zip file**. If Kodi prompts for **Unknown sources**, allow it only for a ZIP you trust and return to the installer.
3. Select the ZIP. Wait for Kodi’s installation confirmation. You can turn **Unknown sources** back off.
4. Open **My add-ons → Services → Factrack**. Check that it’s enabled. Choose **Configure** to change how it works.

To update from 0.1.0, select the new ZIP the same way. Both versions use `service.factrack`. Updating the server container alone does not update the Kodi add-on.

## Try a movie

1. Pick a movie with community facts that Kodi has matched in your library. For example, if you own *The Matrix* (1999), try that title.
2. Play full screen with your normal dialogue subtitles or with subtitles off. Leave the add-on set to **Medium** for this example.
3. Try the scene around **3 minutes 30 seconds** in *The Matrix*. The exact time depends on the cut, subtitles and current community track. You can also choose **Heavy** to see more facts.
4. Pause while a card is visible. Resume to see it again, then skip ahead. Only a fact scheduled for the current scene should appear.

A quiet opening is normal. Coverage varies and some titles have no facts yet.

## Connect your own server

Open **My add-ons → Services → Factrack → Configure → Your Factrack server**. Enter the address you use to open Factrack from another device on the same network, for example `http://192.168.1.20:8642`. Save with **OK**. A host and port also work. Use the address of the machine running Factrack. On a separate TV, `localhost` refers to the TV.

With an address saved, the add-on asks your server for a combined track. If the server is unreachable or has no track, it can fall back to the community. Clear the field to use only the community.

## Choose how facts appear

| Setting | What it does |
| --- | --- |
| Show facts while watching | Turn cards on or off. |
| How many facts | Light leaves long gaps. Medium is the default. Heavy shows more of the available facts. |
| Show facts that give away what happens later | Off by default. Turn it on to include notes marked as spoilers. |
| Where on screen | Top by default. Choose Bottom if your player shows dialogue at the top. |

**Already using Factrack subtitles?** When Kodi reports an active Factrack track, the add-on hides its cards to avoid doubling up. Select an ordinary dialogue track or disable subtitles to return to cards. The add-on does not write or switch subtitle files.

## When a card is missing

| Symptom | What to check |
| --- | --- |
| No cards on any movie | Verify the service is enabled and **Show facts while watching** is on. Exit menus, resume playback and check the selected subtitle track. |
| One movie works and another does not | Check Kodi’s movie match and IMDb ID. A title name alone is too ambiguous. For local files, a tag such as `Film (1999) {imdb-tt0133093}.mkv` or an IMDb ID in the movie’s own `.nfo` can supply the match. |
| Episodes do not match | Check the show’s IMDb ID and the season and episode numbers. For files outside the library, try `Show {imdb-tt0903747}/Season 01/S01E01.mkv`, or a `tvshow.nfo` in the show folder. |
| A stream has no facts | The playback provider must give Kodi usable IDs. For an episode, the series ID and episode numbers are needed. A stream address alone is insufficient. |
| Facts arrive early or late | For local, SMB or NFS files, place a matching dialogue file beside the video. For `Film.mkv`, use `Film.en.srt` or `Film.en.vtt`. Embedded subtitles are not used for timing. Without dialogue, the add-on uses the available runtime and reference timing. |
| Text looks different on another skin | The default Estuary skin is the reference layout. Try it to rule out font or positioning differences. |

## Privacy

The add-on sends title identifiers, season and episode when applicable, and track preferences to the source it queries. Community lookups go to GitHub. With a server configured, community fallback can still contact GitHub. The video, local paths and subtitle contents stay on your device. Kodi stores your settings, including your server address. Keep passwords and tokens out of that field.

## Build and verify

From the repository root run `bash integrations/kodi/build.sh`. The ZIP uses this checkout’s Python client. You can also pass a local SDK file as the first argument. Run `python -m pytest tests/test_kodi_addon.py tests/test_kodi_playback.py` for the automated checks. The [Kodi playback workflow](../../.github/workflows/kodi.yml) runs the packaged service in a disposable Kodi profile on a virtual display.
