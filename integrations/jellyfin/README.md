# Factrack for Jellyfin

[Factrack Server](../../README.md) / [Jellyfin guide](../../docs/JELLYFIN.md) / Subtitle provider

**Get a trivia track from Jellyfin’s own subtitle search.** Install this preview once on the Jellyfin server, choose **Factrack community**, and viewers with subtitle management permission can download English trivia for a movie or episode. You can do this without installing Factrack Server.

**Plugin 0.1.0** · Jellyfin 12 · Tested on Jellyfin 12.4 · [Verification log](VERIFICATION.md)

Looking for automatic downloads, facts beside dialogue, or a way to follow playback on a phone? [Connect Jellyfin to Factrack Server](../../docs/JELLYFIN.md). That setup works without this plugin. Jellyfin’s separate Webhook plugin only sends events.

## Try it

You need administrator access to the Jellyfin host to install the plugin, then permission to manage subtitles to use it. Pick a movie with an IMDb match or a single, numbered TV episode. Use Jellyfin Web for the first search.

### Get the plugin

Choose one way to obtain `Jellyfin.Plugin.Factrack.dll`.

- **Download the tested preview.** Sign in to GitHub, open the [successful Jellyfin plugin run](https://github.com/cmgfender/factrack-server/actions/runs/52027844857) and download **Factrack-Jellyfin-12** under **Artifacts**. Unzip it. The artifact is scheduled to expire on 26 March 2027. [GitHub download help](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-workflow-runs/downloading-workflow-artifacts)
- **Build from the released source.** Follow [Build and check](#build-and-check) below. This path works after the preview download expires.

The 0.7.0 server image and its release archive do not install the plugin. Use the DLL, not the ZIP or the entire source tree.

### Install it on the Jellyfin host

1. Find Jellyfin’s persistent plugins directory. In the official Jellyfin Docker image it is usually `/config/plugins`. Check which host folder or volume you mounted at **Jellyfin’s** `/config`. Factrack Server has its own, separate settings directory.
2. Stop Jellyfin when nobody is watching. Make a folder called `Factrack` inside the plugins directory and place the DLL directly inside it. Keep the file readable by Jellyfin.
3. Start Jellyfin. Open **Dashboard → Plugins**. Look for **Factrack** among the installed plugins, then open its settings.

These two paths refer to the same file when the Docker host maps `/mnt/user/appdata/jellyfin` to Jellyfin’s `/config`.

```text
Host       /mnt/user/appdata/jellyfin/plugins/Factrack/Jellyfin.Plugin.Factrack.dll
Container  /config/plugins/Factrack/Jellyfin.Plugin.Factrack.dll
```

For a native installation, see [Jellyfin’s plugin directory instructions](https://jellyfin.org/docs/general/server/plugins/). If the plugin is missing, check the server version, extra ZIP subfolders, file permissions and Jellyfin’s startup log.

### Choose one source

The plugin starts **Off**. Under **Where should facts come from?**, make one selection and press **Save**. The choice applies to the Jellyfin server.

| Selection | What to enter | What a manual search does |
| --- | --- | --- |
| **Factrack community** | Choose Light, Medium or Heavy. Start with Medium. | Fetches the ranked English track from the public community. No Factrack Server or key needed. |
| **My Factrack Server** | The server root address as seen by Jellyfin, for example `http://192.168.1.20:8642` or `https://media.example.com/factrack` | Looks up this Jellyfin item on your server. Its own source and playback settings apply. |
| **Off** | Nothing | Stops new Factrack search results. Downloaded tracks stay in Jellyfin. |

For **My Factrack Server**, first [connect that very same Jellyfin library](../../docs/JELLYFIN.md#connect-jellyfin-to-factrack-server). Use an HTTP or HTTPS address including any proxy prefix. Leave off `/api`, webhook paths, credentials, keys and query strings. A saved setting confirms that the configuration was stored. Search for a known title to check the connection. The plugin never switches to a direct community lookup after a server miss or outage.

**Privacy and timing.** Community searches send the movie or parent series IMDb ID, episode numbers when applicable, and chosen level to GitHub. The local filename stays on your server. A community track uses its published timing and may contain spoilers. Different cuts may drift. Server mode sends the Jellyfin item ID to your Factrack Server, which may consult its configured collections.

### Find and play one track

1. In Jellyfin Web, open a movie or individual episode. Choose **⋯ → Edit subtitles** and run a manual subtitle search for **English**.
2. Look for **Factrack trivia only** with its source and number of facts. Download that result. Search results expire after ten minutes. Search again if you waited or changed settings.
3. Play the title. Open **Subtitles** and look for **factrack** or **No linguistic content**. English is the search language. Jellyfin stores the downloaded trivia with the `zxx` code so you can distinguish it from English dialogue.
4. Select it. Look for **ⓘ** when a fact comes up. There may be gaps of several minutes. Switch back to your regular dialogue track whenever you like.

Jellyfin handles the download and keeps the original captions separate. The provider skips automatic subtitle jobs and never asks for generation. It offers trivia alone. [Use the server for dialogue and facts together](../../docs/JELLYFIN.md#watch-and-check-the-timing).

### No result?

| What you see | What to check |
| --- | --- |
| No **Edit subtitles** action | Use Jellyfin Web with permission to manage subtitles. Open an episode rather than a series page. |
| Other providers only | Check the saved source, select English and try a manual search. Turn off any perfect-match-only restriction. Look for an existing Factrack track first. |
| A movie works but an episode does not | Check the **series** IMDb ID and the season and episode numbers. The plugin skips multi-episode files and stacked movies. |
| No community match | Check for a published ranked English track at your chosen level. The plugin skips large runtime differences. Another cut can have different timing. |
| No server match | Check the host address, library connection, English facts and item match. Try a title already prepared in Factrack. Check Jellyfin’s logs if the server is unreachable. |
| Source changed but the old track plays | Source changes affect future searches. Jellyfin keeps downloads. Select the existing track if you want it. A detected `.factrack.zxx.srt` file suppresses a duplicate. |
| Download expired | Repeat the search and download the new result promptly. Restarting Jellyfin clears the temporary result cache. |

### Upgrade or remove

To pause searches, choose **Off** and save. To replace the plugin, stop Jellyfin and back up the current plugin folder outside Jellyfin’s plugins directory. Replace the DLL in the same folder, restart and verify the selected source. For removal, move only the Factrack plugin folder out of the plugins directory while Jellyfin is stopped. Restart and check that the entry is gone. Previously downloaded subtitle files remain available.

## Build and check

From a directory where you can create a new checkout, use Git and the .NET 10 SDK. These commands build the version included in the 0.7.0 source release.

```bash
git clone --depth 1 --branch v0.7.0 https://github.com/cmgfender/factrack-server.git
cd factrack-server/integrations/jellyfin
dotnet build Factrack -c Release
```

Install `Factrack/bin/Release/net10.0/Jellyfin.Plugin.Factrack.dll` using the [host steps](#install-it-on-the-jellyfin-host). To run the track and settings checks from the same directory, also install Node.js.

```bash
dotnet run --project Checks -c Release
node check-settings.mjs
```

The [integration workflow](../../.github/workflows/jellyfin-review.yml) uses a disposable Jellyfin container, generated videos and a temporary Factrack Server. Run `verify.py` only in that isolated environment. It sets up a test instance and restarts its container.

[Community data and credits](https://github.com/cmgfender/factrack) · [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) · [Plugin license](../../LICENSE)

The renderer sorts cues, skips overlaps and formats the selected facts as SRT.
