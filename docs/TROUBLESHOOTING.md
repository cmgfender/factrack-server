# Troubleshoot Factrack Server

[Factrack Server](../README.md) / Help · [Jellyfin subtitle plugin](../integrations/jellyfin/README.md#no-result) · [Setup](FIRST-RUN.md)

Start with **Settings → Check setup → Check now**. This checks the connection, media access, subtitles and collections without generating facts. Then open the affected title. Its message tells you whether to fix a match, add subtitles or change playback settings.

## What does the Library say?

| Status | Try this first |
| --- | --- |
| **Not matched** | Correct the movie or series match in Plex, Jellyfin or Emby. For [plain folders](WATCHING.md#media-folders) use **Fix match**. Run **Library actions → Find new titles**. |
| **No facts yet** | Use **Community matches** to check coverage. Try **Check again** if a new track has appeared. For uncovered titles, [add or import a fact](LIBRARY.md#import-facts). |
| **No subtitles** | Choose **Subtitle help**. Check the filename and language, then [try an English subtitle](#the-movie-has-subtitles-but-factrack-cannot-use-them). |
| **Queued** or **Working** | Check **In progress** before requesting the same work again. Picture subtitles can require a full read of the video. |
| **Ready to review** | Open the title, check the drafts, save and send the track to the selected player. |
| **Ready** | [Find the track in the player](#ready-but-no-track-in-the-player). |
| **Error** | Check the title message and fix the underlying connection, storage or permission issue before choosing **Try again**. |

## The page will not open

- On Unraid, check that Factrack is running under **Docker** and use **WebUI**. Check the host port if you changed it from `8642`.
- On a phone, use the server’s LAN address. `localhost` would mean the phone. A reverse proxy may also need the configured [base path](INSTALL.md#password-and-proxy-settings).
- With Docker, run `docker logs --tail 50 factrack` or `docker compose logs --tail 50 factrack`. If the page loads but the Library fails, choose **Try again**. During a restart, allow the first scan to finish.
- If a domain fails but the LAN address works, check the configured host and proxy headers. [Lost the password?](INSTALL.md#password-and-proxy-settings)

## The library is empty or the folder is read-only

1. Clear the search and filters. Verify you selected the intended media server, account and libraries.
2. Check **Settings → Where your media is → Libraries**. Compare both sides of the [folder mapping](INSTALL.md#map-the-same-files). For plain folders use **Change folders**.
3. Check that `/media` contains the videos inside Factrack. A container can see a directory even when its underlying network share is offline. If a video is a symbolic link, its target must also be accessible.
4. Ensure the media mount is read/write and the container’s user can create files in that movie’s directory. Use the PUID and PGID guidance from setup. Apply changes and run **Check now** again.
5. For a missing collection, check **Settings → Advanced settings → Community facts → Test community connection**. Check the repository address, network and any private token before replacing a collection.

## The movie has subtitles but Factrack cannot use them

For `Movie (2024).mkv`, use `Movie (2024).en.srt` in the same folder. Match the entire video filename before the extension. Play those subtitles first and verify they belong to that cut. A full English dialogue track is more useful than forced subtitles with just a few translated signs.

Embedded English text can also work. Blu-ray PGS and DVD VobSub are pictures. Factrack can time community facts from them when enough cues align. For dialogue plus facts, generation or a weak picture match, add English text. When a new subtitle arrives, retry the title or let the server check again.

## Ready but no track in the player

1. Open **How to see these facts while you watch** on the title page. Check that at least one fact is selected. Note the track name and the first timestamp.
2. Check the movie’s folder for `.zxx.srt` or `.Factrack.zxx.srt`. A combined track ends in `.mis.srt` by default. If someone is watching in Jellyfin, stop playback on that title and allow the server to finish adding files.
3. If the file exists, reopen the video. In [Plex](PLEX.md#when-plex-cannot-find-a-track), open **⋯ → Refresh Metadata** for that title. In [Jellyfin](JELLYFIN.md#watch-and-check-the-timing) or [Emby](EMBY.md#when-a-title-or-track-is-missing), refresh the title’s metadata. A local player may need you to load the external SRT manually.
4. Check the [player labels](WATCHING.md). If Plex shows [Unknown](PLEX.md#choose-a-track-in-plex) or Emby shows [two SRT entries](EMBY.md#choose-a-track-in-emby), compare the tracks at the first fact time. If you see dialogue alone, check whether you selected the regular English track instead of the combined track.

**Only the trivia track appears.** Check **Settings → Advanced settings → Subtitle tracks → Write the dialogue + facts track**. The two codes must differ. Provide English text for dialogue.

**Only using Jellyfin’s standalone plugin?** It downloads trivia alone. [Troubleshoot a missing search result](../integrations/jellyfin/README.md#no-result).

## Timing looks wrong or no facts appear

Check the title’s playback preview. Try **English** for the fact language and check the selected categories, source, amount and spoiler filter. Local edits do not appear under **Community only**. A long quiet stretch can be normal.

Verify the edition and the actual video being played. A theatrical and extended cut may need different subtitles. Correct any mismatched dialogue and refresh the library after a file replacement. The standalone community plugin uses published timing. For a different cut, try the [server connection](JELLYFIN.md) with dialogue that matches that copy.

**An edited file is blocking updates.** Save your edits somewhere safe first. On the affected title, **Use Factrack’s facts again** allows the server to take over that subtitle file. Prefer editing facts in the Library if you want the changes preserved.

## The phone cannot see playback

Play through the connected Plex, Jellyfin or Emby library and open **Now playing** on your LAN. Confirm the account and active player. If there are multiple sessions, choose the correct screen. If a paired app follows the wrong person, check **Settings → Phones and tablets → Follows**.

If playback appears but the clock stalls, check that the player is reporting progress to the media server. Reopen the page after reconnecting. A player reading a plain video file cannot supply a server playback session. [Phone walkthrough](WATCHING.md#follow-playback-on-a-phone)

## Get help

Record the version from the footer, player and device, library type, title status, and steps to reproduce. For timing issues, include the edition, runtime and the expected and observed time.

**Settings → Check setup → Download diagnostics** exports logs, redacted settings, checks and title status. Inspect it for names, file paths and addresses before sharing. Never upload a backup, access key, pairing code or private webhook URL in a public report.

[Open a server issue](https://github.com/cmgfender/factrack-server/issues/new/choose) · [Email support](mailto:help@charleschuckcharlie.com) · [Report a security issue privately](../SECURITY.md) · [Correct a community fact](https://github.com/cmgfender/factrack/issues/new?template=wrong-note.yml)
