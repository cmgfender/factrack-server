# See your first fact

[Factrack Server](../README.md) / First run · [Installation](INSTALL.md) · [Troubleshooting](TROUBLESHOOTING.md)

**The goal is one movie, one free track and one fact you can see on screen.** You can try this without paying for generation or processing your whole library.

Already have a working server? [Start in the Library](#find-your-first-fact). Only want to download trivia inside Jellyfin 12? Use the [standalone plugin tutorial](../integrations/jellyfin/README.md).

## Before you start

- [Install the server](INSTALL.md) on Unraid or a Docker host. Map the same media files your player sees. The server needs write access beside the videos.
- Pick a movie with English dialogue subtitles and a community match. An English `.srt` or embedded text track is ideal. If you have *The Shawshank Redemption* (1994), it is a useful first example.
- Use your browser on the same network. Open the container’s **WebUI** or `http://YOUR-SERVER:8642`. Replace `YOUR-SERVER` with the host’s address.

![The setup wizard with its media choices](../unraid/screenshots/4-setup.png)

## Connect one library

On **Where is your media?**, follow the row for your setup.

| Choose | Do this | Check |
| --- | --- | --- |
| **[Plex](PLEX.md#connect-your-library)** | Choose **Sign in with Plex**. Approve the sign-in in the other tab, return and choose **Use this server**. | You see the right Plex server name. |
| **Jellyfin** | Enter the server address. Choose **Connect**, then enter the code in a signed-in Jellyfin app under **Quick Connect**. [Full walkthrough](JELLYFIN.md) | Factrack advances after approval. |
| **[Emby](EMBY.md#connect-your-library)** | Enter the Emby server address, choose **Connect** and sign in with a local Emby user who can see the movies. | The movie library is listed. |
| **Just folders of video files** | Browse inside `/media`. Open your movies folder, choose **Add this folder**, check the path and choose **Use these folders**. | The path points to your films. [Folder matching](WATCHING.md#media-folders) |

On **Pick libraries**, start with one movie library. Clear any other selected libraries for this trial. Compare the folder on the left with the matching path inside Factrack on the right. A green indicator means the folder was found. If a path is missing, [check the mount](INSTALL.md#map-the-same-files) before continuing.

## Try one title

1. On **Where facts come from**, select **Community facts only**. No provider key is needed.
2. On **How it shows up**, start with **Medium** and **Ranked if available**. Leave **Show facts that give away the story** off. Enable the dialogue and facts track if you want captions.
3. For a single-movie trial, turn off **Get facts for new titles automatically**. On **Try one title**, leave the option to add facts to all matches unchecked. With automatic checks enabled, a later scheduled check can still pick up other titles.
4. Choose **Get facts** beside a title marked **Free**. Use **Check progress** while it works or **Preview facts** if a track is ready. If suggestions are unavailable, finish setup and try the Library once the community list loads.
5. Set a password for the pages. Select **Finish setup**, then open **Settings → Check setup → Check now**. Resolve any media access or collection errors before starting a larger job.

## Find your first fact

1. Open **Library**. If you used the wizard to prepare a movie, look under **Ready to watch**. Otherwise, select **Available to add** and choose **Get facts** beside one free match.
2. Wait for **Ready**. Open the title, then expand **How to see these facts while you watch**. Write down the time of the first fact.
3. Play that same version of the movie. Open **Subtitles** and choose [**No linguistic content** in Plex](PLEX.md#choose-a-track-in-plex), **Factrack** in Jellyfin or [**Factrack.zxx** under **(SRT)** in Emby](EMBY.md#choose-a-track-in-emby). With a local player, open the matching `.zxx.srt` file. [See all track names](WATCHING.md).
4. Start ten seconds before the first fact. For example, if the page says `08:30`, seek to `08:20` and play through it. A line starting with **ⓘ** should appear. Open the fact in the Library to read its supporting passage.

**Nothing appeared?** Check the [title status and subtitle menu](TROUBLESHOOTING.md). If no community track exists, try another movie from **Available to add**. A title can have a match and still need usable subtitles.

## After the first movie

- [Follow the film on a phone](WATCHING.md#follow-playback-on-a-phone) without changing the TV’s captions.
- [Add one show or the rest of your library](LIBRARY.md#add-a-show-or-a-library). Confirm the library and count before starting.
- [Turn on scheduled checks](ADMIN.md#new-titles-and-webhooks) when you are ready for new additions.
- [Back up your settings](ADMIN.md#back-up-and-restore) before moving to another machine.
