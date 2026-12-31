# Factrack Server

## Rediscover the movies and shows you already own

**Catch the cameo. Spot the continuity mistake. Find out how they filmed that shot.** Factrack puts trivia on screen as the scene plays, right in Plex, Jellyfin, Emby or your favorite subtitle player.

**Free on Unraid and Docker.** Get community facts automatically. No Plex Pass, paid key or new TV app required.

**[Install on Unraid](https://ca.unraid.net/apps/factrack-1cw3r1v1aerls7)** · [Run with Docker](https://github.com/cmgfender/factrack-server/blob/main/docs/INSTALL.md#docker-compose) · [Try your first movie](https://github.com/cmgfender/factrack-server/blob/main/docs/FIRST-RUN.md)

**Player guides** · [Plex](https://github.com/cmgfender/factrack-server/blob/main/docs/PLEX.md) · [Jellyfin](https://github.com/cmgfender/factrack-server/blob/main/docs/JELLYFIN.md) · [Emby](https://github.com/cmgfender/factrack-server/blob/main/docs/EMBY.md) · [Other players](https://github.com/cmgfender/factrack-server/blob/main/docs/WATCHING.md#media-folders)

![A fact appears beneath the dialogue as the scene plays](https://raw.githubusercontent.com/cmgfender/factrack-server/main/docs/demo.gif)

<sub>Factrack’s dialogue and facts track playing over a sample film.</sub>

**If your player shows subtitles, it can show Factrack.** Keep watching on your smart TV, in Infuse, Plezy or VLC. Factrack adds a small subtitle file beside your movie. Your original video stays untouched.

- **Turn your library into a trivia night.** Find movies and episodes with community facts, add a whole show, or let Factrack pick up new arrivals.
- **Watch together, your way.** See facts alone, mix them with dialogue, or keep the TV clear and read along on a phone.
- **Go behind the scenes.** Open a fact to read the passage behind it and follow the source. Hide spoilers for a first watch.
- **Host it yourself.** Keep your collection on your server. No Factrack account, ads or tracking.

**Already on Unraid?** Open **Apps → Factrack → Install**, point **Media** at your media share with read/write access and select **Apply**. Open **WebUI**, choose **Community facts only**, then try a movie from **Library → Available to add**.

| Find a title | Read the evidence | Follow on a phone |
| --- | --- | --- |
| [![Library with title statuses](https://raw.githubusercontent.com/cmgfender/factrack-server/main/unraid/screenshots/1-library.png)](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md) | [![A fact with its supporting passage](https://raw.githubusercontent.com/cmgfender/factrack-server/main/unraid/screenshots/2-notes-with-proof.png)](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md#edit-a-fact-and-check-its-proof) | [![Now playing on a phone](https://raw.githubusercontent.com/cmgfender/factrack-server/main/unraid/screenshots/3-now-playing-phone.png)](https://github.com/cmgfender/factrack-server/blob/main/docs/WATCHING.md#follow-playback-on-a-phone) |

<sub>Examples from the test library. [Official site](https://charleschuckcharlie.com/factrack/server) · [Community](https://charleschuckcharlie.com/factrack/community) · [Open standard](https://charleschuckcharlie.com/factrack/standard)</sub>

## Start here

[See what changed in 0.8.1](https://github.com/cmgfender/factrack-server/blob/main/docs/releases/v0.8.1.md) · [Update an existing server](https://github.com/cmgfender/factrack-server/blob/main/docs/ADMIN.md#update-factrack) · [Find a missing track](https://github.com/cmgfender/factrack-server/blob/main/docs/TROUBLESHOOTING.md)

| What do you want to do? | Start with |
| --- | --- |
| Try one movie for free | [Go from installation to the first fact](https://github.com/cmgfender/factrack-server/blob/main/docs/FIRST-RUN.md). Choose **Community facts only**. |
| Turn on facts for one movie or a series in Plex | [Connect Plex](https://github.com/cmgfender/factrack-server/blob/main/docs/PLEX.md) or [select a track for your account](https://github.com/cmgfender/factrack-server/blob/main/docs/PLEX.md#turn-on-a-track-from-factrack). |
| Get facts automatically in Jellyfin | [Connect Jellyfin to Factrack Server](https://github.com/cmgfender/factrack-server/blob/main/docs/JELLYFIN.md#connect-jellyfin-to-factrack-server). No plugin required. |
| Use Jellyfin without running Factrack Server | [Install the Jellyfin 12 preview](https://github.com/cmgfender/factrack-server/blob/main/integrations/jellyfin/README.md). Search for a trivia track by hand. |
| Watch in Emby | [Connect Emby](https://github.com/cmgfender/factrack-server/blob/main/docs/EMBY.md) or [tell two SRT tracks apart](https://github.com/cmgfender/factrack-server/blob/main/docs/EMBY.md#choose-a-track-in-emby). |
| Show timed fact cards in Kodi | [Install the Kodi add-on](https://github.com/cmgfender/factrack-server/blob/main/integrations/kodi/README.md). Keep your dialogue subtitles on. Community facts work without a server. |
| Open a local video in VLC, Kodi or Infuse | [Use a folder and an external subtitle file](https://github.com/cmgfender/factrack-server/blob/main/docs/WATCHING.md#media-folders). |
| Keep dialogue on the TV and facts on a phone | [Follow playback in the phone browser](https://github.com/cmgfender/factrack-server/blob/main/docs/WATCHING.md#follow-playback-on-a-phone). |
| Add a show, change the frequency or hide spoilers | [Manage your library](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md). |
| Correct, import or contribute a fact | [Edit a fact and check its proof](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md#edit-a-fact-and-check-its-proof). |
| Update, move or monitor a server | [Backups, upgrades and automation](https://github.com/cmgfender/factrack-server/blob/main/docs/ADMIN.md). |
| Build an integration | [API tutorial](https://github.com/cmgfender/factrack-server/blob/main/docs/API.md) · [Command line](https://github.com/cmgfender/factrack-server/blob/main/docs/COMMAND-LINE.md) · [Development](https://github.com/cmgfender/factrack-server#development) |

## How it works

1. **Find a match.** Factrack reads your selected libraries and checks enabled community collections for each movie or episode. Coverage varies by title.
2. **Match your copy.** English subtitles give Factrack a timeline. It can account for differences such as a longer intro. It skips facts that it cannot place confidently.
3. **Choose how to watch.** The server writes small `.srt` files beside your video. The video stays unchanged. Your player can show facts alone or together with dialogue.
4. **Check a source.** Open a title in the Library to see the facts, timestamps and available evidence. You can correct a fact or hide it locally.

The server contacts the collections you enable. Optional generation uses your chosen provider and can cost money. [What leaves your server](https://github.com/cmgfender/factrack-server/blob/main/docs/ADMIN.md#what-leaves-your-server)

## Run it on Unraid (or any Docker host)

**On Unraid**, keep **Config** on persistent storage. If your media server calls a share `/data` and Factrack calls it `/media`, the [folder mapping example](https://github.com/cmgfender/factrack-server/blob/main/docs/INSTALL.md#map-the-same-files) shows which folder goes where.

**For Docker**, replace both example host paths with existing directories. Use a dedicated settings folder. Never use a shared appdata root as `/config` because startup can change file ownership. The default container user is `99:100`. [Choose the right permissions or use Compose](https://github.com/cmgfender/factrack-server/blob/main/docs/INSTALL.md).

```bash
docker run -d --name factrack --restart unless-stopped -p 8642:8642 \
  --mount type=bind,src=/mnt/user/media,dst=/media \
  --mount type=bind,src=/mnt/user/appdata/factrack,dst=/config \
  ghcr.io/cmgfender/factrack-server:latest
```

Open `http://YOUR-SERVER:8642` on your home network. Set a password during setup and keep the port private. [Installation and network settings](https://github.com/cmgfender/factrack-server/blob/main/docs/INSTALL.md) · [Security](https://github.com/cmgfender/factrack-server/blob/main/SECURITY.md)

### Watch your first fact

1. Connect one library. Choose **Community facts only** and leave spoilers off.
2. In **Try one title**, pick a match and choose **Get facts**. Already set up? Open **Library → Available to add** instead.
3. Once the title says **Ready**, open **How to see these facts while you watch** on its title page. Note the time of the first fact.
4. Play the same copy in your usual player. Choose the track below and start a few seconds before that time. Look for **ⓘ**.

| Player | Facts only | Dialogue and facts |
| --- | --- | --- |
| [Plex](https://github.com/cmgfender/factrack-server/blob/main/docs/PLEX.md#choose-a-track-in-plex) | No linguistic content (ZXX) | Uncoded language (MIS) |
| [Jellyfin](https://github.com/cmgfender/factrack-server/blob/main/docs/JELLYFIN.md#watch-and-check-the-timing) | Factrack | Subtitles + Factrack |
| [Emby](https://github.com/cmgfender/factrack-server/blob/main/docs/EMBY.md#choose-a-track-in-emby) | Factrack.zxx under (SRT) | Subtitles+Factrack.mis under (SRT) |
| Plezy or local files | ZXX or `.zxx.srt` | MIS or `.mis.srt` |

These are the server’s default labels. The combined track needs English text subtitles. Some players display only a code or **Unknown**. [Find a missing track](https://github.com/cmgfender/factrack-server/blob/main/docs/TROUBLESHOOTING.md#ready-but-no-track-in-the-player)

## Plex

**Choose a track before you sit down.** Open a ready title in Factrack and select **How to see these facts while you watch → Turn on facts in Plex**. For a series, you can turn on trivia for every episode that already has facts. The choice follows the connected Plex account across its devices. Other viewers can select a track in their own player. [Set up Plex and try one movie](https://github.com/cmgfender/factrack-server/blob/main/docs/PLEX.md)

## Jellyfin

**For automatic facts**, choose Jellyfin during setup, connect with Quick Connect or your Jellyfin credentials and map your media folders. The server writes the tracks. Jellyfin discovers them when it refreshes the title. If someone is watching, Factrack waits to add a new file so their subtitle selection stays put. [Walk through setup, playback and subtitle preferences](https://github.com/cmgfender/factrack-server/blob/main/docs/JELLYFIN.md)

**For an occasional download**, the separate [Factrack plugin for Jellyfin 12](https://github.com/cmgfender/factrack-server/blob/main/integrations/jellyfin/README.md) adds a result to **Edit subtitles**. Choose **Factrack community** to use it on its own, or **My Factrack Server** to query a connected library. Search in **English**, download **Factrack trivia only**, then select it during playback. The preview ships separately and starts off.

**For faster detection of new titles**, Jellyfin’s [optional Webhook plugin](https://github.com/cmgfender/factrack-server/blob/main/docs/JELLYFIN.md#tell-factrack-about-new-titles) tells Factrack Server when a movie or episode arrives. It does not download subtitles. Automatic library checks also work without it.

## Emby

**Keep your dialogue subtitles and add trivia.** In Emby, open **Subtitles** and look for **Subtitles+Factrack.mis** under **(SRT)**. Choose **Factrack.zxx** for trivia alone. If both entries look alike, use the first fact time on the title’s page to check which is which. [Connect Emby, check the files and try both tracks](https://github.com/cmgfender/factrack-server/blob/main/docs/EMBY.md)

## Kodi

**Find something to watch with facts.** The 0.2.0 preview adds a browser inside Kodi. Search movies and episodes, see which titles match your library, read a scene timeline or play your own copy. [Open the preview guide](integrations/kodi/README.md#open-factrack-in-kodi). The published 0.1.1 ZIP provides automatic cards.

**Get trivia cards over the video while keeping dialogue subtitles.** Install [Factrack for Kodi](https://github.com/cmgfender/factrack-server/blob/main/integrations/kodi/README.md) on the device you watch on. Play a movie or episode Kodi recognizes. Cards appear at the relevant scene and follow you when you skip ahead. Choose how often you see them and whether they go at the top or bottom.

Community facts work on their own. Enter your Factrack Server address in the add-on to include your own library’s facts. If you already use Factrack subtitles, switch to a dialogue track to see the cards. [Try your first movie](https://github.com/cmgfender/factrack-server/blob/main/integrations/kodi/README.md#try-a-movie)

## Where your media is

Factrack reads one source at a time. Under **Settings → Where your media is**, switching replaces the connection. Existing subtitle files stay beside the videos.

| Source | How titles are identified | Guide |
| --- | --- | --- |
| Plex | Plex matches and provider IDs | [Sign in and turn on a track](https://github.com/cmgfender/factrack-server/blob/main/docs/PLEX.md) |
| Jellyfin · experimental | Jellyfin library items and provider IDs | [Quick Connect and folder paths](https://github.com/cmgfender/factrack-server/blob/main/docs/JELLYFIN.md) |
| Emby · experimental | Emby library items and provider IDs | [Connect Emby and read the track labels](https://github.com/cmgfender/factrack-server/blob/main/docs/EMBY.md) |
| Media folders · experimental | File or folder IDs, metadata and title lookup | [Name a file or fix a match](https://github.com/cmgfender/factrack-server/blob/main/docs/WATCHING.md#media-folders) |

## Works with the apps you already run

Everything here is optional. **Settings** gives each address to copy and the steps for each app.

| App | What it adds |
| --- | --- |
| [Radarr and Sonarr](https://github.com/cmgfender/factrack-server/blob/main/docs/ADMIN.md#connect-a-sender) | New films, episodes and better copies get their facts within minutes, with any media server or plain folders. |
| [Seerr, Overseerr and Jellyseerr](https://github.com/cmgfender/factrack-server/blob/main/docs/ADMIN.md#connect-a-sender) | A request gets its facts soon after it becomes available. |
| [Bazarr](https://github.com/cmgfender/factrack-server/blob/main/docs/ADMIN.md#connect-a-sender) | A title that waited for subtitles gets its facts once Bazarr saves them. |
| [Tautulli](https://github.com/cmgfender/factrack-server/blob/main/docs/ADMIN.md#connect-a-sender) | Tells Factrack about new and playing titles in Plex, without Plex Pass. |
| [Kodi](https://github.com/cmgfender/factrack-server/blob/main/integrations/kodi/README.md) | Timed cards over your own video. The 0.2.0 preview adds a searchable catalog and matches from your Kodi library. |
| [Home Assistant](https://github.com/cmgfender/factrack-server/blob/main/integrations/home-assistant/README.md) | Your library in numbers, what is playing and the fact on screen, for dashboards and automations. |
| [Homepage](https://github.com/cmgfender/factrack-server/blob/main/docs/ADMIN.md#dashboard-counts) | Library counts on your dashboard. |
| [Discord, Slack, Telegram, Pushover, ntfy, Gotify and Apprise](https://github.com/cmgfender/factrack-server/blob/main/docs/ADMIN.md#send-notifications) | One message when facts are ready or something needs you. |

## Where facts come from

**Community matches** includes titles already prepared and titles that still need subtitles. **Available to add** narrows that list to matches you can request. **Ready to watch** shows prepared tracks. The counts overlap. Each episode counts separately.

A **Listed by** filter helps you browse a particular collection. **Get facts** checks enabled collections in Settings order. [Choose collections and playback sources](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md#choose-which-facts-to-show)

## Your facts and the community's

Try [editing one fact](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md#edit-a-fact-and-check-its-proof), [importing a set](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md#import-facts) or [sharing with the community](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md#share-with-the-community). Changes stay local until you choose to share. Review the GitHub draft before submitting it.

## How facts are made

Community tracks already contain timed facts. For gaps, you can optionally have a provider draft facts from dialogue and reference material. Factrack checks the quoted material and can run a second review. Read the evidence before publishing. [Try one title and understand the limits](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md#try-optional-generation)

## The Apple TV app

![A fact on screen over a film in the Factrack Apple TV app](https://raw.githubusercontent.com/cmgfender/factrack-server/main/docs/apple-tv/fact-card.jpg)

The optional Apple TV app shows facts as cards over your video. Pause to see nearby facts, open a card to read its source, or browse titles by their facts.

| Pause to see the facts around you | Open a fact for its proof |
|---|---|
| ![Paused, with the facts just before and coming up](https://raw.githubusercontent.com/cmgfender/factrack-server/main/docs/apple-tv/paused.jpg) | ![The Facts panel with a fact, its quote and a code to open the source](https://raw.githubusercontent.com/cmgfender/factrack-server/main/docs/apple-tv/proof.jpg) |

<sub>Screenshots from the app's own tests, playing Night of the Living Dead (1968).</sub>

**[Try the beta on TestFlight](https://testflight.apple.com/join/gxu6gt4T)**. It works with the community's facts on their own, or with
this server too.

The Apple TV app has a separate subscription. You can use the free server and community facts with your existing subtitle player.

## For app developers

[Read notes for a playing item](https://github.com/cmgfender/factrack-server/blob/main/docs/API.md) · [Open format and client libraries](https://github.com/cmgfender/factrack#show-factrack-in-your-app) · [Swift player](https://github.com/cmgfender/factrack-player)

Your server provides interactive examples at `/api/docs` and a schema at `/openapi.json`. Start with a title already marked **Ready**.

<a id="try-it"></a>
<a id="extra-sources"></a>
<a id="other-ai-providers"></a>
<a id="research-on-the-web-too"></a>
<a id="options"></a>

### Command line and optional generation

The [command-line tutorial](https://github.com/cmgfender/factrack-server/blob/main/docs/COMMAND-LINE.md) walks through rendering a saved track, fitting it to another copy and generating a track in a separate folder. See [extra sources](https://github.com/cmgfender/factrack-server/blob/main/docs/COMMAND-LINE.md#extra-sources), [provider settings](https://github.com/cmgfender/factrack-server/blob/main/docs/COMMAND-LINE.md#providers), [web research](https://github.com/cmgfender/factrack-server/blob/main/docs/LIBRARY.md#try-optional-generation) and [command options](https://github.com/cmgfender/factrack-server/blob/main/docs/COMMAND-LINE.md#options).

## Development

From a checkout with Python 3.10 or newer and FFmpeg installed, use a virtual environment. CI uses Python 3.12. Run these commands on a development machine with test data.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]' -c constraints.txt
python -m pytest -q
python -m playwright install chromium webkit
CHECK_WEBKIT=1 python tests/e2e/run_e2e.py /tmp/e2e
python tests/e2e/survey.py
```

The walkthrough uses generated videos and simulated services. Find screenshots under `/tmp/e2e/shots`. Run `factrack serve` to open a development server on port 8642 with settings in `./data`. The [Jellyfin plugin checks](https://github.com/cmgfender/factrack-server/blob/main/integrations/jellyfin/README.md#build-and-check) use a separate project.

## FAQ

**Do I need a subscription to get community facts?** Factrack checks for new titles at no charge. The optional [Plex webhook](https://github.com/cmgfender/factrack-server/blob/main/docs/PLEX.md#pick-up-new-titles) requires Plex Pass and the [Emby webhook](https://github.com/cmgfender/factrack-server/blob/main/docs/EMBY.md#pick-up-new-titles) requires Emby Premiere. Your player may have its own account or playback requirements.

**What if I only have picture subtitles?** Factrack can use the times of Blu-ray PGS or DVD VobSub cues for community facts when they match clearly. Add English text for combined dialogue or generation.

**Can I read facts without changing anyone’s subtitles?** Open [Now playing](https://github.com/cmgfender/factrack-server/blob/main/docs/WATCHING.md#follow-playback-on-a-phone) on your phone while streaming from Plex, Jellyfin or Emby.

**Why is my title missing?** Check the [library match, mount and permissions](https://github.com/cmgfender/factrack-server/blob/main/docs/TROUBLESHOOTING.md). The community may have no track for that movie or episode yet.

## Support the project

The Factrack server is free and open source. If it's useful to you, you can support it on
**[Patreon](https://www.patreon.com/cw/charleschuckcharlie)**. Support pays for development time and the tools behind
it, so the server stays free and independent. Not able to give? A GitHub star, a bug report, or a fact added or fixed
in the [community](https://charleschuckcharlie.com/factrack/community) helps too.

## How Factrack is made (AI disclosure)

Factrack is written with the help of AI coding assistants (Anthropic's Claude), directed and reviewed by its
maintainer, who decides what ships. Every change passes the test suite and an end-to-end run in a real browser before
an image is published, and the code is open source, so all of it can be read and checked.

## Help and problems

- [Troubleshoot a missing track, timing problem or failed connection](https://github.com/cmgfender/factrack-server/blob/main/docs/TROUBLESHOOTING.md). Start with **Settings → Check setup → Check now**.
- [Report a server bug](https://github.com/cmgfender/factrack-server/issues/new/choose). Include your server version, player, steps and what you expected. Review diagnostics for private details before sharing.
- [Report a wrong community fact](https://github.com/cmgfender/factrack/issues/new?template=wrong-note.yml). Editing a fact on your own server only changes your copy.
- **A security problem?** Please report it privately: see [SECURITY.md](https://github.com/cmgfender/factrack-server/blob/main/SECURITY.md).
- **Anything else:** help@charleschuckcharlie.com for help, info@charleschuckcharlie.com for everything else.
- [Ask for help on the Unraid forum](https://forums.unraid.net/topic/201685-support-factrack-trivia-for-the-movies-and-shows-you-already-own-in-any-player/).
- [The Community Apps listing](https://ca.unraid.net/apps/factrack-1cw3r1v1aerls7) links here. The template is [`unraid/factrack.xml`](https://github.com/cmgfender/factrack-server/blob/main/unraid/factrack.xml) and
  the repository profile is [`ca_profile.xml`](https://github.com/cmgfender/factrack-server/blob/main/ca_profile.xml).

## License

MIT. Community facts are CC BY-SA 4.0 (see the [Factrack repository](https://github.com/cmgfender/factrack)).

The Docker image is built on the official Python image and holds a small FFmpeg made from Debian's source for it, each
under its own license (FFmpeg: LGPL 2.1 or later). Python's source is at
[hub.docker.com/_/python](https://hub.docker.com/_/python), FFmpeg's at
[sources.debian.org](https://sources.debian.org/src/ffmpeg/), and how it is built is in
[`docker/build-ffmpeg.sh`](https://github.com/cmgfender/factrack-server/blob/main/docker/build-ffmpeg.sh). The image names the exact version and holds the license in
`/usr/local/share/doc/ffmpeg/`.

When it researches on the web, factrack-server names itself
(`factrack-server/<version> (+https://github.com/cmgfender/factrack-server)`) and skips pages a site's robots.txt
asks it not to read.

Factrack is an independent project, not affiliated with or endorsed by Plex, Jellyfin, Emby, Unraid or any studio
or TV channel. Their names are used only to say what Factrack works with.
