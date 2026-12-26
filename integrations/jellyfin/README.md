# Factrack for Jellyfin

Preview for Factrack Server 0.7.0 • Plugin 0.1.0 • Jellyfin 12

Download timed English trivia through Jellyfin’s built-in subtitle search. Community works on its own. Factrack Server is optional.

## Try it

1. Stop Jellyfin. Put `Jellyfin.Plugin.Factrack.dll` in a folder named `Factrack` inside the Jellyfin plugins directory. With the official Docker image this is usually `/config/plugins/Factrack/` in the container. Keep the folder in persistent storage.
2. Start Jellyfin. Under Dashboard → Plugins, open Factrack and select your source. Save it. The plugin stays off until you choose.
3. In Jellyfin Web, open a movie or a single episode, choose Edit subtitles, then search for English. You need permission to manage subtitles.
4. Choose **Factrack trivia only** and download it. During playback, open Subtitles and select the track labeled **factrack** or **No linguistic content**. It contains trivia alone. Choosing another track returns to your usual subtitles.

### Choose one source

- **Factrack community** uses ranked English facts from the Factrack community on GitHub. A manual search sends the movie or series IMDb ID, optional season and episode numbers, and selected level to GitHub. It does not send the local filename. Timing is based on the community edition and can vary by cut. Facts may contain spoilers.
- **My Factrack Server** uses the item ID from this Jellyfin instance. Connect that same library in Factrack Server first. Enter an HTTP or HTTPS address reachable from the Jellyfin host, including a reverse proxy path if applicable. Do not paste a webhook, token or password. If this server is offline or lacks a track, the plugin does not look up the title on GitHub. Factrack Server applies its own source settings.

You do not need the Jellyfin Webhook plugin. This provider makes read-only lookups, never requests generation and skips automated subtitle jobs. Jellyfin handles subtitle saving. A download remains on disk after you disable or remove the provider.

### No result?

Check the saved source, English search language and existing subtitle list. Community requires a matching IMDb ID on the film or parent series and a published English track. Multi-episode files, stacked movies and significantly different community runtimes are skipped. If the result expires, search again. Server mode never substitutes a community lookup. If the server already wrote a trivia track, use it directly.

### Upgrade or remove

Stop Jellyfin and keep a backup of the current plugin folder. Replace the DLL in that same folder for an upgrade, or remove only the Factrack plugin folder to uninstall. Restart Jellyfin and check the selected source. Do not keep two versions in the plugins directory.

## Build and check

From this directory, with the .NET 10 SDK, run `dotnet build Factrack -c Release`, `dotnet run --project Checks -c Release` and `node check-settings.mjs`. The DLL is in `Factrack/bin/Release/net10.0/`. The integration check uses a disposable Jellyfin 12.4 container, generated silent media and a temporary Factrack Server. Use the isolated workflow environment for `verify.py`.

Community source and credits are available in [Factrack](https://github.com/cmgfender/factrack). Community data uses [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). The subtitle renderer orders cues, omits overlaps and formats the text as SRT. Plugin code uses the repository license.
