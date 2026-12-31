# Watch in your own player

[Factrack Server](../README.md) / Watching · [First movie](FIRST-RUN.md) · [Plex](PLEX.md) · [Jellyfin](JELLYFIN.md) · [Emby](EMBY.md) · [Missing subtitles](TROUBLESHOOTING.md#ready-but-no-track-in-the-player)

Start with a title marked **Ready**. Its **How to see these facts while you watch** panel previews the subtitle names for your settings and estimates when the first fact appears. This is a quick way to check a track that starts with several minutes of silence.

## Plex

[Connect Plex and prepare your first movie](PLEX.md). For a ready title, choose **Turn on facts in Plex** or **Turn on dialogue + facts** on the title’s Factrack page. This changes the selection for the connected account across its devices. You can also [select every ready episode of a show](PLEX.md#turn-on-a-track-from-factrack).

**Choosing in the player?** Look for **SRT External** in the subtitle menu.

| What you want | Plex | Plezy | File beside `Movie.mkv` |
| --- | --- | --- | --- |
| Only the facts | No linguistic content | ZXX | `Movie.zxx.srt` |
| Dialogue and facts | Uncoded language | MIS | `Movie.mis.srt` |
| Dialogue alone | Your usual language | Your usual language | For example `Movie.en.srt` |

Some clients show **Unknown**. Try the external track at a known fact time. [If Plex cannot find it, check the file and refresh the title.](PLEX.md#when-plex-cannot-find-a-track)

## Jellyfin

[Follow the Jellyfin walkthrough](JELLYFIN.md) for automatic tracks, subtitle preferences, Quick Connect and webhooks. The separate [Jellyfin 12 plugin](../integrations/jellyfin/README.md) adds trivia-only downloads to manual subtitle search.

## Emby

[Connect Emby and check the movie folder](EMBY.md). During playback look under **(SRT)** for **Factrack.zxx** for trivia alone or **Subtitles+Factrack.mis** for dialogue and trivia. Some apps show the same label twice. [Compare the tracks at a known fact time](EMBY.md#choose-a-track-in-emby).

## Kodi

For fact cards, [install Factrack for Kodi](../integrations/kodi/README.md) on the player. This also works without a server. Select your usual dialogue subtitles or turn subtitles off. If you prefer the server’s Factrack subtitle track, select it instead and the cards will step aside.

## Media folders

Use this option for a collection of local files with a player such as VLC, Kodi or Infuse. A separate media server is optional.

1. In setup, choose **Just folders of video files**. Open a folder under `/media`, select **Add this folder** and check the path. Repeat for any additional folders. Select **Use these folders**.
2. Give each movie a recognizable title and year. An ID in braces or an accompanying `.nfo` file helps matching. Name the subtitle after the video, preserving the year and punctuation.

```text
/media/Movies/
  The Shawshank Redemption (1994) {imdb-tt0111161}/
    The Shawshank Redemption (1994).mkv
    The Shawshank Redemption (1994).en.srt
```

3. Open the Library. If Factrack guessed wrong, open **Fix match**. Search by title and year or paste the correct IMDb ID and select **Use this id**. For a series, check the season and episode numbers. Leave **Every episode in this show's folder** checked only if all those files belong to the same show.
4. Once **Ready**, reopen the video. Choose `.zxx.srt` or `.mis.srt` from the subtitle menu. If your player does not discover it automatically, use its option to load an external subtitle file.

Factrack can look up a name and year on Wikidata. If configured, an OpenSubtitles API key (`opensubtitles_api_key`) allows a file hash lookup before a name search. [How title matching works](https://github.com/cmgfender/factrack/blob/main/SPEC.md#appendix-d-finding-the-title-of-a-video-file)

For new files, use [scheduled checks or Radarr and Sonarr](ADMIN.md#connect-a-sender). A local player opening a plain file does not report playback to Factrack.

## Follow playback on a phone

Want to keep ordinary captions on the TV? Let the phone show the trivia instead. This works when Plex, Jellyfin or Emby reports the playing session to Factrack.

1. On the TV, play a prepared title **through the connected media server**. Leave the TV’s subtitles however you like.
2. On the same network, open the address shown under **How to watch** on the phone. For example, use `http://192.168.1.20:8642/now`. Sign in to the web interface if prompted.
3. If you see **Which screen are you watching?**, select the right player. Confirm the title and playback position. Pause the TV and check that the phone changes to **Paused** once the player reports it.
4. Keep the page open. Use **Keep this screen on** if your browser offers it. The browser view follows the session while it is open.

![Now playing with a recent fact and playback position](screenshots/now-playing.png)

### Pair an app

The browser view above needs no pairing. For a compatible app, open **Settings → Phones and tablets** from a trusted device. Use **Show a code to scan** or enter the server address in the app and approve the matching code in Settings. Keep the scan code private.

Choose whose playback the paired device **Follows**. Prefer your own playback or a particular profile on a shared server. Choose **Remove** to revoke a device. This feature is unavailable with plain folders.

[Nothing is playing?](TROUBLESHOOTING.md#the-phone-cannot-see-playback) · [Adjust the frequency](LIBRARY.md#choose-which-facts-to-show) · [Apple TV app](../README.md#the-apple-tv-app)
