# Watch Factrack in Jellyfin

[Factrack Server](../README.md) / [Install](INSTALL.md) / Jellyfin

**Want facts to appear in the subtitle menu whenever you add a movie?** Connect Jellyfin to Factrack Server. You can keep your regular Jellyfin app on every TV. Start with one movie and leave both plugins out of the setup.

**Want to try one movie without running another server?** Use the [Factrack subtitle provider for Jellyfin 12](../integrations/jellyfin/README.md). Install it on the Jellyfin host once and choose **Factrack community**.

| What you want | What to install | What to expect |
| --- | --- | --- |
| Automatic tracks, local edits, or dialogue and facts together | Factrack Server | The server writes subtitle files next to each video. |
| A manual English trivia download from inside Jellyfin | [Factrack plugin](../integrations/jellyfin/README.md) · preview | Jellyfin downloads a facts-only subtitle from the selected source. |
| Faster detection of new titles on a connected server | [Jellyfin Webhook plugin](#tell-factrack-about-new-titles) · optional | Jellyfin sends Factrack Server a new item ID. The regular checks still work. |

The server connection is experimental in 0.8.0. The **Jellyfin 12** requirement applies to the standalone provider. You can use the server connection on Jellyfin 10.11. If you already see **Factrack** in the movie’s subtitles, [go straight to playback](#watch-and-check-the-timing).

## Connect Jellyfin to Factrack Server

### 1. Check the addresses and the files

[Install Factrack Server](INSTALL.md) with access to the same movies and shows Jellyfin uses. Give Factrack permission to create subtitle files beside the videos. Jellyfin needs to see those files too.

Here is one example with two containers on one machine. Replace `192.168.1.20` and the paths with yours.

| What you are opening | Example | Where it goes |
| --- | --- | --- |
| Factrack Server | `http://192.168.1.20:8642` | Your browser. Also the **My Factrack Server** plugin field if you use it. |
| Jellyfin | `http://192.168.1.20:8096` | Factrack’s **Jellyfin address** field |
| Movies on the host | `/mnt/user/media/Movies` | The folder holding your actual files |
| The same movies inside Jellyfin | `/data/movies` | Left side of Factrack’s folder mapping |
| The same movies inside Factrack | `/media/Movies` | Right side of the mapping, if `/mnt/user/media` is mounted at `/media` |

Inside a container, `localhost` points back to that container. Use a LAN address or a service name reachable from the other container. Preserve any reverse proxy path such as `/jellyfin`.

### 2. Sign in and pick a library

1. Open Factrack. Under **Where is your media?**, select **Jellyfin**. On a configured server use **Settings → Where your media is → Use a different place**. Connecting another source replaces the active one.
2. Enter the Jellyfin address and select **Connect**.
3. If Factrack displays a code, open your profile in a Jellyfin app where you are already signed in. Choose **Quick Connect**, enter the code there and approve it. Return to Factrack. You can also select **Use a user name and password instead**. [Jellyfin’s Quick Connect guide](https://jellyfin.org/docs/general/server/quick-connect/)
4. Under **Pick libraries**, select one movie library. Verify that the right side of each path points at the matching folder inside Factrack. Green means the folder was found. If the paths are missing, Jellyfin may require an administrator account to report them.
5. Finish setup with **Community facts only**. On an existing installation, check the connection under **Settings → Check setup → Check now**. Use **Library → Library actions → Find new titles** to refresh the list.

**Checkpoint** — You should see the same title and year in both libraries. If Jellyfin matched the wrong film, correct it there first. A green path alone does not prove that Factrack can write to the folder.

### 3. Prepare one title

1. Pick a movie that nobody is currently watching. English text subtitles give you the best first test.
2. In Factrack, open **Library → Available to add**. Choose **Get facts** beside a match marked **Free**. If the movie is already **Ready**, open it instead.
3. Open **How to see these facts while you watch** on the title page. Note the first fact’s approximate time.
4. Check the movie’s folder. For a video called `Example (2024).mkv` the folder might look like this.

```text
Example (2024).mkv
Example (2024).en.srt
Example (2024).Factrack.zxx.srt
Example (2024).Subtitles + Factrack.mis.srt
```

The `.en.srt` line represents existing dialogue. An embedded English text track can work too. The last file requires usable dialogue text and **Settings → Advanced settings → Subtitle tracks → Write the dialogue + facts track**. Picture subtitles can sometimes time trivia alone.

## Watch and check the timing

1. In Jellyfin, open the movie and start playback. Open **Subtitles**.
2. Choose **Factrack** for trivia by itself. Choose **Subtitles + Factrack** to read the dialogue too. Pick your usual dialogue track or turn subtitles off to stop seeing facts.
3. Seek to just before the first fact time you noted. Watch through that point and look for **ⓘ**. There may be several minutes between facts.

**Missing from the menu?** Finish playback on any other screen using that title. Jellyfin can renumber tracks when it finds a new file, so Factrack waits until the title is closed before adding one. Let the refresh complete, then reopen the title. If the file exists but still does not appear, use the movie’s **⋯ → Refresh metadata** in Jellyfin and check the [missing-track guide](TROUBLESHOOTING.md#ready-but-no-track-in-the-player).

### Choose when facts appear

Jellyfin may select an external subtitle automatically. Each viewer controls this in **Jellyfin → Settings → Subtitles**. These preferences can affect other movies too.

- **Choose each time.** Set **Subtitle mode** to **Only Forced**, then select Factrack when you want it.
- **Prefer facts.** On Jellyfin 12 or newer, set **Preferred subtitle language** to **No linguistic content** when using Factrack’s default `zxx` code.
- **Keep captions on the TV.** Choose your usual dialogue track. Open [Now playing](WATCHING.md#follow-playback-on-a-phone) in a phone browser to follow a connected library.

## Tell Factrack about new titles

By default Factrack checks Jellyfin for additions every ten minutes. Stop here if that is fast enough. The following shortcut uses [Jellyfin’s Webhook plugin](https://jellyfin.org/docs/general/server/notifications/). It is independent of the Factrack subtitle provider.

1. In Factrack, open **Settings → Advanced settings → Schedule** and enable **Pick up new titles as they arrive**.
2. Open **Settings → Where your media is → Jellyfin webhook**. Copy the whole address, including the key. Treat it like a password. Use an address the Jellyfin host can reach.
3. In Jellyfin’s dashboard, install **Webhook** from the plugin catalog if needed. Restart Jellyfin when prompted, then open the plugin’s settings. If it asks for **Server Url**, enter Jellyfin’s own address.
4. Choose **Add Generic Destination**, give it a name such as `Factrack` and tick **Enable**. Paste the private address into **Webhook Url**. Select **Item Added** under notification type and **Movies** and **Episodes** under item type.
5. Leave **Send All Properties** off so the template is used. Paste this into **Template** and save.

```json
{"NotificationType":"{{NotificationType}}","ItemId":"{{ItemId}}"}
```

**Verify delivery.** Add one new movie or episode to a connected Jellyfin library. Once Jellyfin identifies it, look in Factrack’s log for `Jellyfin webhook: ItemAdded` followed by an item ID. Confirm the title appears in the Library. A delivery confirms a new item arrived. A community match and suitable timing are still needed to produce a subtitle.

If the title only appears at the regular check, verify **Enable**, the destination address, the template and access between containers. For a 403, copy the complete webhook address again. Do not share it in an issue. Disable just the destination to go back to polling.

[Webhook fields in v22](https://github.com/jellyfin/jellyfin-plugin-webhook/blob/v22/Jellyfin.Plugin.Webhook/Configuration/Web/config.html) · [Resolve a connection issue](TROUBLESHOOTING.md) · [Standalone plugin help](../integrations/jellyfin/README.md#no-result)
