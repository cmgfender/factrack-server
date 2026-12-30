# Watch Factrack in Emby

[Factrack Server](../README.md) / Emby · [Installation](INSTALL.md) · [Other players](WATCHING.md)

**Already have a title marked Ready?** Play it in Emby, open **Subtitles** and look for the small line under **(SRT)**. Choose **Factrack.zxx** for trivia alone or **Subtitles+Factrack.mis** to keep the dialogue too. [If the tracks look identical, try this playback check.](#choose-a-track-in-emby)

Emby support is experimental in Factrack Server 0.8.1. Factrack adds subtitle files beside your movies and episodes. You can use your usual Emby app. No plugin is needed to get community facts.

## Connect your library

1. [Install Factrack Server](INSTALL.md) and give it read/write access to the same media as Emby. Open Factrack’s **WebUI** and select **Emby** on the **Where is your media?** screen.
2. Enter the **Emby address** and select **Connect**. Check that Factrack found your Emby server before signing in. If you also run Jellyfin, check the published port for each container.
3. Enter the **User name** and **Password** for a user on that Emby server, then select **Sign in**. Factrack uses the server’s local sign-in and saves the returned token. An [Emby Connect](https://www.emby.media/support/articles/Emby-Connect.html) account can have a different password.
4. On **Pick libraries**, select one movie library. Compare the Emby folder on the left with the same folder inside Factrack on the right. Choose **Continue**.

Here is an example with both containers running on one Unraid host. Substitute your own addresses and folders.

| Where to look | Example | What to check |
| --- | --- | --- |
| Browser | `http://192.168.1.20:8642` | Opens Factrack |
| **Emby address** in Factrack | `http://192.168.1.20:8096` | Reaches Emby from Factrack |
| Unraid host | `/mnt/user/media/Movies` | Contains your movies |
| Left side of **Pick libraries** | `/data/Movies` | Emby sees the movies here |
| Right side of **Pick libraries** | `/media/Movies` | Factrack can create files here |

Inside a container, `localhost` refers to that container. If you use a reverse proxy, include the server’s path prefix. [More folder examples](INSTALL.md#map-the-same-files)

**Already set up?** Open **Settings → Where your media is → Libraries** to edit mappings, then **Save libraries**. If another source is connected, connecting Emby through **Use a different place** replaces it. Previously written subtitles remain on disk.

## Prepare one movie

1. Choose **Community facts only**. In **How it shows up**, enable **Also make a "dialogue + facts" track** if you want captions. For a one-movie trial, turn off **Get facts for new titles automatically**. On the next screen, leave the option to process all matches unchecked.
2. Under **Try one title**, choose a **Free** movie with English text subtitles. Select **Get facts**, set a password and choose **Finish setup**. On an existing server, choose **Library → Available to add → Get facts**.
3. Run **Settings → Check setup → Check now**. When your movie is **Ready**, open it in Factrack and expand **How to see these facts while you watch**. Note the time of the first fact.
4. If you want to check the files, look next to the video. For a movie named `Film.mkv`, the default files look like this.

| File | What it contains |
| --- | --- |
| `Film.en.srt` | Existing English dialogue, if stored separately |
| `Film.Factrack.zxx.srt` | Trivia only |
| `Film.Subtitles + Factrack.mis.srt` | Dialogue and trivia together, when enabled and English text is available |

Embedded English text also works. For a long filename, Factrack may drop the track name and keep just the video name plus `.zxx.srt` or `.mis.srt`. [How Emby recognizes external subtitles](https://emby.media/support/articles/Subtitles.html)

## Choose a track in Emby

Start the same movie or episode in Emby. Open **Subtitles** in the player. Each viewer chooses their own track here.

| What you want | Look under **(SRT)** for | What you should see |
| --- | --- | --- |
| Facts only | **Factrack.zxx** | Occasional trivia starting with **ⓘ** |
| Dialogue and facts | **Subtitles+Factrack.mis** | Dialogue between trivia cues |
| Dialogue alone | Your usual language | Ordinary captions |
| No text on the TV | **Off** | [Read facts on a phone](WATCHING.md#follow-playback-on-a-phone) if you like |

**Two entries both say (SRT)?** If the first fact is at `08:30`, select the first candidate and play from `08:20`. Look for **ⓘ**, then listen for a line of dialogue after the fact. If you also see that line, you picked the combined track. Try the other entry at the same timestamp to compare. Emby 4.8 may label trivia **No linguistic content**.

Emby can [remember the previous selection](https://emby.media/learn/articles/subtitles/selection/Subtitle-Selection.html). To stop seeing trivia, choose your regular captions or **Off** in that player. You can leave the files in place for everyone else.

## When a title or track is missing

| What you see | What to do |
| --- | --- |
| Emby rejects the sign-in | Test the local user directly on your Emby server. Check the address and port. Factrack uses a user name and password for Emby. Quick Connect is for Jellyfin. |
| Empty library or no paths | Check that the user can see the library. Emby may require an administrator to report folder paths. Check the [mount and write access](TROUBLESHOOTING.md#the-library-is-empty-or-the-folder-is-read-only). |
| Wrong film or episode | Check the year, series, season and episode in Emby. Correct the match there, then run **Library → Library actions → Find new titles** in Factrack. |
| Ready but no SRT entry | Confirm the file is beside the exact copy you played. Reopen the title in Emby. If it is still absent, use **⋯ → Refresh metadata** for that title and reopen playback. |
| No combined track | Enable **Settings → Advanced settings → Subtitle tracks → Write the dialogue + facts track**. [Picture subtitles](TROUBLESHOOTING.md#the-movie-has-subtitles-but-factrack-cannot-use-them) can sometimes time trivia but cannot supply dialogue text. |
| File present but no facts | Confirm the first fact time and [check the amount and categories](LIBRARY.md#choose-which-facts-to-show). For a different cut, check the English captions against that copy. |

## Pick up new titles

Enable **Settings → Advanced settings → Schedule → Pick up new titles as they arrive**. Factrack checks Emby about every ten minutes. You can stop here if that works for you.

**Optional shortcut with Emby Premiere.** [Webhooks](https://www.emby.media/support/articles/Webhooks.html) let Emby tell Factrack about a new movie or episode sooner.

1. Open Factrack at an address reachable from Emby. Copy the full **Emby webhook** address under **Settings → Where your media is**. Keep the key private.
2. In Emby Server, check for **Webhooks** in the installed plugins. If missing, install it from the **Notifications** section of the plugin catalog. Restart Emby if prompted.
3. In Emby Web, open your user preferences and choose **Notifications → Add Notification → Webhooks**. Paste the Factrack address. Under **Library**, enable **New Media Added**. Check that the library filter includes your test library, then save. [Emby’s notification instructions](https://emby.media/support/solutions/articles/44001159719-notifications/)
4. Add a movie or episode to that library. Look for `Emby webhook: library.new` in Factrack’s log and confirm the item appears in the Library. A test notification alone cannot prove that a real library addition will be picked up.

If you get a 403, copy the entire address again, including `kind=emby` and the key. To return to regular checks, disable just this notification in Emby.

[Add a show](LIBRARY.md#add-a-show-or-a-library) · [Fix timing](TROUBLESHOOTING.md#timing-looks-wrong-or-no-facts-appear) · [Get help](TROUBLESHOOTING.md#get-help)
