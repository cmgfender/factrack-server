# Watch in your own player

[Factrack Server](../README.md) / Watching · [First movie](FIRST-RUN.md) · [Jellyfin](JELLYFIN.md) · [Missing subtitles](TROUBLESHOOTING.md#ready-but-no-track-in-the-player)

Start with a title marked **Ready**. Its **How to see these facts while you watch** panel previews the subtitle names for your settings and estimates when the first fact appears. This is a quick way to check a track that starts with several minutes of silence.

## Plex

1. During setup select **Plex → Sign in with Plex**. Complete sign-in in the other tab. Select the right server, choose **Use this server**, then pick the libraries you want.
2. Verify that each Plex path points to the same files [inside Factrack](INSTALL.md#map-the-same-files). Enable **Use local assets** in the Plex library so it picks up external subtitles.
3. Prepare [one community match](FIRST-RUN.md#find-your-first-fact). On its Factrack page open **How to see these facts while you watch**.
4. Choose **Turn on facts in Plex** or **Turn on dialogue + facts**. On an episode, tick **Every episode of this show that has facts** first if you want the same selection across the show.
5. Play the movie in Plex. The selection applies to the Plex account connected to Factrack across that account’s devices. Other viewers can choose their own track in the player.

**Prefer to choose in the player?** Open the subtitle menu during playback. Plex labels external tracks by language code. Select the SRT External entry where available.

| What you want | Plex | Plezy | File beside `Movie.mkv` |
| --- | --- | --- | --- |
| Only the facts | No linguistic content | ZXX | `Movie.zxx.srt` |
| Dialogue and facts | Uncoded language | MIS | `Movie.mis.srt` |
| Dialogue alone | Your usual language | Your usual language | For example `Movie.en.srt` |

Some clients show **Unknown**. Try the external track at a known fact time. If it is missing, refresh the movie’s metadata. When there are multiple cuts, check that you started the same copy you prepared. To stop, choose your regular subtitles or **Turn subtitles off**.

## Jellyfin

[Follow the Jellyfin walkthrough](JELLYFIN.md) for automatic tracks, subtitle preferences, Quick Connect and webhooks. The separate [Jellyfin 12 plugin](../integrations/jellyfin/README.md) adds trivia-only downloads to manual subtitle search.

## Emby

1. In setup, select **Emby**. Enter the address as seen by the Factrack host, such as `http://192.168.1.20:8096`. Select **Connect** and sign in.
2. Select your libraries, compare paths and run **Settings → Check setup → Check now**. Prepare a title with English text subtitles.
3. Play it in Emby. Look below **(SRT)** for **Factrack.zxx** or **Subtitles+Factrack.mis**. Some clients show two SRT entries. Try the first for trivia. Older Emby clients may display **No linguistic content**.
4. If neither appears, choose **⋯ → Refresh metadata** for the title and reopen it.

On disk, both Jellyfin and Emby use `Movie.Factrack.zxx.srt` and `Movie.Subtitles + Factrack.mis.srt` with the default codes.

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

For new files, use [scheduled checks or Radarr and Sonarr](ADMIN.md#new-titles-and-webhooks). A local player opening a plain file does not report playback to Factrack.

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
