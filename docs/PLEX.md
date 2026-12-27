# Watch Factrack in Plex

[Factrack Server](../README.md) / Plex · [Installation](INSTALL.md) · [Other players](WATCHING.md)

**Already have a movie marked Ready?** Open it in Factrack, expand **How to see these facts while you watch** and press **Turn on facts in Plex**. Start the movie in Plex with the same account. If someone else set up Factrack, [pick the track in your own player](#choose-a-track-in-plex).

For your first movie, you need a Plex library and [Factrack Server](INSTALL.md) with access to the video files. Community facts work without Plex Pass or a plugin. Your usual Plex app plays the movie.

## Connect your library

1. Open Factrack’s **WebUI**. Under **Where is your media?**, choose **Plex → Sign in with Plex**. Complete sign-in in the new tab and return to Factrack.
2. Under **Pick your server**, check the name and choose **Use this server**. Choose the server whose media folders you can share with Factrack. Being able to stream a movie in Plex alone does not give Factrack access to its files.
3. On **Pick libraries**, select one movie library for your first test. Check the folder on the right against the folder Plex reports on the left. Each should lead to the same movie.
4. Select **Continue**. Choose **Community facts only**. In **How it shows up**, leave spoilers off and enable **Also make a "dialogue + facts" track** if you want captions. For a one-movie trial, turn off **Get facts for new titles automatically**. On the next screen, leave the option to process all matches unchecked.

**Example on Unraid.** If Plex sees your movies at `/data/Movies` and Factrack sees them at `/media/Movies`, enter `/media/Movies` on the right. Both containers must point to the same [media share](INSTALL.md#map-the-same-files). A green indicator means the folder exists. Factrack also needs permission to create a subtitle file there.

**Already set up?** Use **Settings → Where your media is → Libraries** to change folders and choose **Save libraries**. If you are switching from a different source, choosing **Use a different place** and connecting Plex replaces the previous connection. Existing subtitle files stay on disk.

## Prepare one movie

1. On **Try one title**, pick a **Free** match with English dialogue subtitles and choose **Get facts**. Set a password and select **Finish setup**. On an existing server, use **Library → Available to add → Get facts**.
2. Run **Settings → Check setup → Check now**. Resolve any folder or permission warnings. Open **Library → Ready to watch** and select your movie.
3. Expand **How to see these facts while you watch** and note the first fact time. If it says no facts match, check the [amount and categories](LIBRARY.md#choose-which-facts-to-show) before looking in Plex.

## Turn on a track from Factrack

In **How to see these facts while you watch**, choose **Turn on facts in Plex** for trivia alone or **Turn on dialogue + facts** for both. Wait for confirmation. If the movie was already playing, stop and reopen it. These buttons select the track on the connected Plex account across its devices. Other people can still pick their own.

**For a series**, [prepare the episodes](LIBRARY.md#add-a-show-or-a-library), then open one ready episode. Tick **Every episode of this show that has facts** before choosing the track. Check the number of episodes in the confirmation. This selects tracks for episodes already prepared. Repeat for future episodes once they are ready.

**To switch back**, choose your usual dialogue track in Plex. **Turn subtitles off** disables captions too. Clear the episode checkbox first if you only want to change this episode.

## Choose a track in Plex

During playback, open **Subtitles**. Plex often labels external subtitles by language. Look for **SRT External** and use this table with the default settings.

| What you want | Plex menu | Plezy or short label | File beside `Film.mkv` |
| --- | --- | --- | --- |
| Facts only | No linguistic content | ZXX | `Film.zxx.srt` |
| Dialogue and facts | Uncoded language | MIS | `Film.mis.srt` |
| Dialogue alone | Your usual language | Your usual language | Original text or embedded captions |

**Check the result.** If the first fact is at `08:30`, start at `08:20` and watch for **ⓘ**. Long gaps between facts are normal. If your app says **Unknown**, try each external track at that same time. Prefer captions on the TV and facts on a phone? [Open Now playing](WATCHING.md#follow-playback-on-a-phone).

## When Plex cannot find a track

| What you see | What to do |
| --- | --- |
| Sign-in timed out or the server is missing | Allow the Plex sign-in tab, check the account and try again. If you manage the server and already have a token, **Use a server URL and token instead** lets you connect directly. Enter only your own trusted Plex address and keep the token private. |
| No button in Factrack | Check that Plex is connected and the title is **Ready** with a first fact time. With a custom English track code, select the track manually to avoid confusing it with English captions. |
| Plex is looking for the file | Factrack asks Plex to refresh it. Wait a minute and retry. If needed, open the movie in Plex Web and choose **⋯ → Refresh Metadata**. Reopen the player. |
| Still missing | Check for the file beside the exact cut you played. Factrack skips optimized copies in the `Plex Versions` folder. If no file exists, [check the mount and permissions](TROUBLESHOOTING.md#the-library-is-empty-or-the-folder-is-read-only). |
| Only the facts track appears | Enable **Settings → Advanced settings → Subtitle tracks → Write the dialogue + facts track**. The combined track needs [English text subtitles](TROUBLESHOOTING.md#the-movie-has-subtitles-but-factrack-cannot-use-them). |

The current [Plex Movie](https://support.plex.tv/articles/advanced-settings-plex-movie-agent/) and [Plex TV Series](https://support.plex.tv/articles/advanced-setting-plex-tv-series-agent/) agents read local subtitles even with **Use local assets** off. For older agents, see [Plex’s local subtitle instructions](https://support.plex.tv/articles/200471133-adding-local-subtitles-to-your-media/).

## Pick up new titles

Under **Settings → Advanced settings → Schedule**, enable **Pick up new titles as they arrive**. Factrack checks about every ten minutes. For a manual check, choose **Library → Library actions → Find new titles**.

**Optional shortcut with Plex Pass.** The [Plex webhook](https://support.plex.tv/articles/115002267687-webhooks/) lets Plex alert Factrack when something arrives. The server owner needs an active Plex Pass for this option.

1. Open Factrack at an address Plex can reach. Copy the entire **Plex webhook** address from **Settings → Where your media is**. Keep its key private.
2. In Plex Web, open your account settings, choose **Webhooks** and add the address. Save it.
3. Add a movie to a selected Plex library. Once Plex identifies it, look for `Plex webhook: library.new` in Factrack’s log, then check the Library. An event confirms delivery. The movie still needs a community match and usable timing.

[Manage a library](LIBRARY.md) · [Fix timing](TROUBLESHOOTING.md#timing-looks-wrong-or-no-facts-appear) · [Schedule and notifications](ADMIN.md#new-titles-and-webhooks)
