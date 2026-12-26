# Factrack server

### If your player shows subtitles, it shows Factrack.

**Rediscover the movies and shows you already own.** Facts pop up while you watch, and every fact shows its proof.

![A trivia fact popping up under the dialogue, as a subtitle](docs/demo.gif)

<sub>The subtitle file Factrack writes, playing over a made-up film.</sub>

Keep the player you have. The server writes a small subtitle file next to each
video, and your media server offers it like any other subtitle. So it works in the Plex app, Jellyfin, Emby, Infuse,
Plezy, VLC or a smart TV, on your TV, phone or computer. Open the subtitles menu, pick the facts track (Plex lists it
as "No linguistic content"), and facts appear on screen. No new app, nothing to install on your TV.

- **Every fact is proved:** a word-for-word source quote and a link.
- **Your whole library, automatically:** new titles get facts within minutes.
- **Free, private, open source:** no account, no ads, no tracking.

**[Install on Unraid](https://ca.unraid.net/apps/factrack-1cw3r1v1aerls7)** · [Docker](https://github.com/cmgfender/factrack-server#run-it-on-unraid-or-any-docker-host) ·
[Official site](https://charleschuckcharlie.com/factrack/server) ·
[Community](https://charleschuckcharlie.com/factrack/community)

**First visit** · Open **Library → Available to add** and pick a title. **Get facts** there is free: the community already has them. **Community matches** includes titles already on your server and those that still need English text subtitles. **Ready to watch** shows prepared facts tracks. The counts overlap and each episode counts separately.

| The Library on your server | A title's facts, each with its proof | Optional: facts on your phone too |
|---|---|---|
| ![Library](https://raw.githubusercontent.com/cmgfender/factrack-server/main/unraid/screenshots/1-library.png) | ![Facts with proof](https://raw.githubusercontent.com/cmgfender/factrack-server/main/unraid/screenshots/2-notes-with-proof.png) | ![Now playing](https://raw.githubusercontent.com/cmgfender/factrack-server/main/unraid/screenshots/3-now-playing-phone.png) |

<sub>Screenshots from the end-to-end test, with made-up films.</sub>

## How it works

1. **Point it at your library.** Plex, or Jellyfin, Emby or plain folders (experimental). Setup takes about five minutes.
2. **It gathers facts.** The community's checked facts first. An AI you choose can fill gaps with your own key;
   any fact its source doesn't back up is thrown out.
3. **It times them to your copy,** so facts land on the right line in any cut or rip.
4. **Press play in your usual player** and pick the Factrack subtitle track.

Also: Light, Medium or Heavy amounts, spoilers off for first-time viewers, and **Now playing** on any phone.
Built on the open [Factrack standard](https://charleschuckcharlie.com/factrack/standard); the
[Apple TV app](https://github.com/cmgfender/factrack-server#the-apple-tv-app) is in beta.

## The Apple TV app

![A fact on screen over a film in the Factrack Apple TV app](docs/apple-tv/fact-card.jpg)

Subtitles put Factrack in any player. The Apple TV app shows how good it can get when a player is built around it:
facts as pop-up cards over your own library, the proof one press away, every fact for a title in one place, and a tab
for finding something to watch by its facts.

| Pause to see the facts around you | Open a fact for its proof |
|---|---|
| ![Paused, with the facts just before and coming up](docs/apple-tv/paused.jpg) | ![The Facts panel with a fact, its quote and a code to open the source](docs/apple-tv/proof.jpg) |

<sub>Screenshots from the app's own tests, playing Night of the Living Dead (1968).</sub>

**[Try the beta on TestFlight](https://testflight.apple.com/join/gxu6gt4T)**. It works with the community's facts on their own, or with
this server too.

It's meant to be an awesome way to watch, and it isn't the only way. Factrack is an open standard, so anyone can build
their own app, for any screen, and make it better than ours. Start with the
[open standard](https://github.com/cmgfender/factrack), the
[ready-made libraries](https://github.com/cmgfender/factrack#show-factrack-in-your-app), the
[open-source Swift player](https://github.com/cmgfender/factrack-player), or
[this server's API](#for-app-developers).

The Apple TV app is a separate app with a subscription, which helps pay for Factrack's development. This server, the
standard and the community's facts stay free.

## Run it on Unraid (or any Docker host)

Images are built for amd64 and arm64. `:latest` is the newest [release](https://github.com/cmgfender/factrack-server/releases);
pin one with its version (`:0.7.0`, or `:0.7` to get its fixes). `:main` follows every change as it's merged, for
trying things out before a release.
On Unraid, open **Apps**, search for **Factrack** and click **Install**: it's in Community Apps
([its listing](https://ca.unraid.net/apps/factrack-1cw3r1v1aerls7); the template is
[`unraid/factrack.xml`](https://github.com/cmgfender/factrack-server/blob/main/unraid/factrack.xml)). Set **Media** to the same share your media server uses, read/write, then
**Apply**.

```bash
docker run -d --name factrack -p 8642:8642 \
  -v /mnt/user/media:/media \
  -v /mnt/user/appdata/factrack:/config \
  ghcr.io/cmgfender/factrack-server:latest
```

Open `http://YOUR-SERVER:8642`. The setup wizard starts with **where your media is**: sign in to Plex, Jellyfin
(with a Quick Connect code) or Emby, or pick folders of video files. Then it walks through picking libraries (it finds
your media folders automatically), choosing where facts come from (community tracks only, Claude, Gemini, any
OpenAI-compatible API, or Ollama), how it shows up, and making a first track. An Unraid template is in [`unraid/`](https://github.com/cmgfender/factrack-server/blob/main/unraid/factrack.xml).

New titles get facts within minutes: the server asks Plex, Jellyfin or Emby every 10 minutes whether anything
was added (no Plex Pass needed), and reacts at once to a webhook if you set one up. Media folders are looked at on
each scheduled check (once a day at 3 AM by default, in the server's time zone: Unraid passes its own as `TZ`).

When setup finishes, the server checks everything a first run depends on (your media server or folders, that it can see and write next to
your video files, subtitles, fact repositories, AI settings) and says what to fix. Run it again any time from
**Settings > Check setup**.

It runs as user 99, group 100 (Unraid's `nobody:users`), so the files it writes match the rest of your shares. Set
`PUID` and `PGID` to change that (`-e PUID=1000 -e PGID=1000`), or `PUID=0` to run as root. On first start it takes
over its settings folder from older versions that ran as root. `UMASK` (such as `-e UMASK=002`) sets the
permissions of the subtitle files it writes, as in other containers.

**Password.** The last step of setup asks for a password for the pages; without one, anyone on your network can
open them. Set or change it any time in **Settings > Password**. Plex apps, the Plex webhook and apps using the public API (`/api/v1`) keep working without
it. Forgot it? Stop the container, delete the `ui_password_hash` line from `settings.json` in the settings folder,
and start it again. Either way, the server refuses changes sent from other web sites.

**Opening it at a web address.** Until a password is set, the pages only open at a home-network address: an IP
address, a bare machine name (`tower`), or a name ending in `.local`, `.lan`, `.home.arpa` or `.ts.net`. That stops
a web page from pointing its own domain at your server to read or change settings. Behind a reverse proxy with your
own domain, set a password, or add `-e FACTRACK_ALLOWED_HOSTS=factrack.example.com`. Ten wrong passwords within
10 minutes pause sign-in for 10 minutes.

To serve it under a path of a domain (example.com/factrack) instead of its own address or subdomain, add
`-e FACTRACK_BASE_PATH=/factrack`. It works whether your proxy passes the path on or strips it.

If the pages open through your proxy but changes are refused, have the proxy pass on the address you typed. In nginx
that is `proxy_set_header Host $http_host;`. Caddy, Traefik and Nginx Proxy Manager already do.

Trying it for the first time? [docs/FIRST-RUN.md](https://github.com/cmgfender/factrack-server/blob/main/docs/FIRST-RUN.md) walks through it, with what you should see at
each step.

What it writes next to each video file (every version Plex has, each fitted to its own subtitles):

| File | What it is | Plex app shows | Plezy shows |
| --- | --- | --- | --- |
| `Movie (Year).zxx.srt` | Facts only | No linguistic content | ZXX |
| `Movie (Year).mis.srt` | The film's own dialogue and the facts together, so you don't have to choose | Uncoded language | MIS |

In any Plex app, pick one of those from the subtitles menu while playing. Plex can't give a subtitle file its own
name, so apps name the track after its language code (some just say Unknown). The codes aren't real languages, so
Factrack's tracks never replace your real subtitles.

Jellyfin and Emby can show a name, so there the files are `Movie (Year).Factrack.zxx.srt` and
`Movie (Year).Subtitles + Factrack.mis.srt`. Jellyfin lists them as "Factrack" and "Subtitles + Factrack". Emby shows
the name in small print under "(SRT)". With Jellyfin's usual settings, it turns on a subtitle file by itself when a
film has one, so facts may be on when you press play. Each person can change that in Jellyfin under
**Settings › Subtitles**: Subtitle mode **Only Forced** stops it, and (Jellyfin 12 or newer) Preferred subtitle
language **No linguistic content** always turns facts on.

## Where your media is

| | How Factrack finds each title | Subtitles it writes | Status |
| --- | --- | --- | --- |
| **Plex** | Plex's own matches (IMDb, TMDB, TVDB ids) | Next to the video; Plex is asked to refresh | Recommended |
| **Jellyfin** | Jellyfin's provider ids. Sign in with Quick Connect or a user name and password | Next to the video; Jellyfin is asked to refresh | Experimental |
| **Emby** | Emby's provider ids. Sign in with a user name and password | Next to the video; Emby is asked to refresh | Experimental |
| **Folders** | Ids in the folder or file name (`{imdb-tt0113277}`), `.nfo` files, then a search of Wikidata by name and year ([SPEC Appendix D](https://github.com/cmgfender/factrack/blob/main/SPEC.md#appendix-d-finding-the-title-of-a-video-file)). Wrong or missing? **Fix match** on the title page | Next to the video, for any player | Experimental |

Factrack reads one place at a time: connecting another (Settings › Where your media is) replaces the current one, and facts already written are kept. Folders must be inside `/media` in the container.
With an OpenSubtitles API key in settings (`opensubtitles_api_key`), a file's hash is tried before its name. For
plain folders the server also plays the files to apps on your own network (`/api/v1/media/files/{id}/stream`); it
refuses anything from outside your network, even behind a reverse proxy.

## Works with the apps you already run

Everything here is optional. **Settings** shows each address to copy and the steps for each app.

| App | What it adds |
| --- | --- |
| **Radarr, Sonarr** | Tell Factrack the moment a film or episode is imported, upgraded, renamed or deleted, whatever your media server. With media folders they also say exactly which title each file is |
| **Seerr, Overseerr, Jellyseerr** | A request that becomes available gets its facts within minutes |
| **Tautulli** | Does what Plex's own webhook does, without a Plex Pass: new titles, and facts the first time someone plays a title |
| **Bazarr** | A film that waited for subtitles gets its facts as soon as Bazarr saves them |
| **Plex, Jellyfin, Emby webhooks** | New titles right away (Plex's needs a Plex Pass, Jellyfin's the Webhook plugin) |
| **Kodi** | [An add-on](integrations/kodi) that shows the facts in a card over the video. It needs no server, and uses yours if you have one. Kodi also shows the subtitle files Factrack writes, like any player |
| **Home Assistant** | [An integration](integrations/home-assistant): your library in numbers, what is playing, and the fact on screen right now, for dashboards and automations |
| **Homepage and other dashboards** | `/api/v1/status` gives this server's counts, with no titles in it and no sign-in (example below) |
| **Discord, Slack, Telegram, Pushover, ntfy, Gotify, Apprise** | One message a batch when new facts are ready, when AI facts wait for your review, or when your media server stops answering. Apprise passes it on to more than 100 other services, email included. Any program that takes JSON works too |

Radarr, Sonarr, Seerr, Tautulli and Bazarr all use one address, `/api/v1/apps/webhook?key=…`: Factrack tells them apart by
what they send. The older `/api/v1/files/webhook` keeps working.

For [Homepage](https://gethomepage.dev), add to `services.yaml`:

```yaml
- Factrack:
    href: http://tower:8642
    widget:
      type: customapi
      url: http://tower:8642/api/v1/status
      mappings:
        - { field: with_facts, label: Titles with facts, format: number }
        - { field: facts, label: Facts, format: number }
        - { field: need_subtitles, label: Need subtitles, format: number }
```

## For app developers

| Endpoint | Returns |
| --- | --- |
| `GET /api/v1/media/{library}/{item}/notes` | Notes already picked and timed to that exact file. The easiest integration. `library` is `plex`, `jellyfin`, `emby` or `files` (from `GET /api/v1/media`); `item` is that library's own id (Plex's ratingKey, Jellyfin's or Emby's item id, a file id from `GET /api/v1/media/files`). `GET /api/v1/plex/{ratingKey}/notes` still works. For media folders, send the same zero-based `version` to `/stream`, `/subtitles` and `/notes` to select a particular video. Omitting it selects the first available file |
| `GET /api/v1/media/files` | The titles in the media folders, each with its `id` and a `stream` address. A big collection comes in pages: `?limit=` (200 unless you ask, 5,000 at most) and `?offset=`, and the answer carries `total` and `next_offset` (null on the last page). Answers only on your own network, like the videos |
| `GET /api/v1/media/files/{id}/subtitles` | The subtitle files beside that video (`Movie.en.srt`, `Movie.en.forced.srt`, `Subs/English.srt`), each with `language`, `forced`, `sdh`, `format` (srt, ass, ssa or vtt) and a `url` that serves the file as it is on disk. Factrack's own trivia tracks are left out. Answers only on your own network |
| `GET /api/v1/status` | Counts for a dashboard: `titles`, `with_facts`, `facts`, `need_subtitles`, `failed`, `in_progress`, and `ok` (false while the media server doesn't answer). Numbers only, no titles |
| `GET /api/v1/match?name=&hash=&size=` | Which title a file is, from its path or name and/or its OpenSubtitles hash and size. `same_copy: true` means this server's notes were made on that exact file |
| `GET /api/v1/tracks/{imdb_id}` | The ready-to-play track (the server's chosen level) |
| `GET /api/v1/tracks/{imdb_id}/bundle` | Every note plus the ranked official master, for apps that offer their own choices |
| `GET /api/v1/tracks/{imdb_id}/notes?from_ms=&to_ms=` | Notes in a time window |
| `GET /api/v1/highlights` | Each of this server's titles: its kinds of fact and top spoiler-free notes, per language (factrack SPEC 9.4) |
| `POST /api/v1/tracks/{imdb_id}/fit` | Send your copy's subtitles (SubRip or WebVTT text) and get the track fitted to it, with stats |
| `GET /api/v1/tracks/{imdb_id}.srt` | Subtitle rendering per the spec |
| `GET /api/v1/tracks/{imdb_id}/quality` | Each note repository's quality tier for the title (Bronze, Silver, Gold, Platinum, SPEC 3.8) and what its next tier needs. A repository's own tiers are passed on as published; one that grades nothing is graded here. This server's own notes never get a tier. `GET /api/v1/tracks` also gives each title the community's tiers as `quality` |
| `POST /api/v1/plex/{ratingKey}/generate?from_ms=` | A title has no notes: have the AI write some now, starting with the 20 minutes from `from_ms` |
| `POST /api/v1/plex/{ratingKey}/generate?fill=true` | Maximalist: the title keeps its notes, and the AI writes notes for stretches of dialogue with none for the server's fill time (default 2 minutes). Poll the same way |
| `POST /api/v1/plex/{ratingKey}/generate?more=true` | Find more: the title keeps every note, and the AI looks for facts none of them covers, anywhere in the film, placed clear of the existing notes. Also at the spec's `POST /api/v1/tracks/{path}/more` (poll `GET` of the same address). Poll the same way |
| `GET /api/v1/plex/{ratingKey}/generate` | How that's going: `state` (idle, queued, working, done, failed, unavailable), `message`, `progress` (0 to 1), `notes`, `covered`, `can_start` and `reason` |

The API and the open format call a fact a *note*. `/openapi.json` describes every answer, field by field, and `/api/docs`
shows it with your own titles. Facts and lists carry an `ETag`: send it back as `If-None-Match`, and an unchanged answer is
an empty `304`.

**Notes for a title that has none.** If `/.well-known/factrack` says `"generate": true`, a player can offer a button
before playback. `POST …/generate` queues the title ahead of everything else, and the AI writes the stretch the viewer
is about to watch first, so they can press play right away. Poll `GET …/generate` every few seconds and show its
`message` and `progress`, and poll `…/notes` to show each note as it arrives. These notes follow the same proof rule as
every AI note (each cites a source and quotes it word for word) and arrive with `reviewed: false`, so say they're
unreviewed. Requests count toward the server's AI limits, and the owner can turn them off (Settings › Let apps ask for
notes); `can_start: false` comes with a `reason` to show.

Every endpoint except `/bundle` takes `?level=light|medium|heavy`, `?set=official|all` and `?lang=en`, so an app can
just show the master or let its users choose. Every endpoint also takes `?categories=` (kinds of notes, e.g. `goofs` or `trivia,details`) and `?source=server|community|both`: only this
server's notes, only the community's, or this server's plus every community note it doesn't have yet, fitted to this
copy. Without it, the server uses its own setting (Settings › How many facts › Where facts come from; default `both`).

A film with more than one cut (a director's cut and a theatrical cut) is timed on one of them. An app with no
subtitles for its copy can pass `?edition=Theatrical%20Cut` (the cut's name, as Plex, Jellyfin or Emby give it) and
`?duration_ms=` (its running time) on `/api/v1/tracks/{id}`, `/notes`, `.srt` and `.vtt`: the notes move to that cut,
and notes in scenes it doesn't have are left out. The fit endpoint doesn't need them: dialogue tells it the cut.

Maximalist is a server Amount, not a spec level: it plays every note (`set=all`) at Heavy spacing, and `GET /api/v1/tracks` reports it as `default.set` `all`, `default.level` `heavy` and `default.amount` `maximalist`. An app that offers Maximalist asks for `set=all&level=heavy`, and can ask for the empty stretches to be filled with `generate?fill=true`.

**Facts on a phone, whatever the player (now playing, factrack SPEC 10.1).** Every player that streams from your Plex,
Jellyfin or Emby tells it what it's playing, so the server can tell your phone: open **Now playing** (`/now`) in any
phone's browser, or pair an app. Pairing: the app calls `POST /api/v1/pair` with its name, shows the `code` it gets,
and polls `GET /api/v1/pair/{request}`; you approve that code under **Settings › Phones and tablets**, and the app gets
a token once. With it (`Authorization: Bearer …`), `GET /api/v1/now-playing` lists your own playback (player, item,
`position_ms` moved on to now, `state`, and `notes_url` for that copy's notes), `GET /api/v1/now-playing/events` sends
the same as Server-Sent Events, and `POST /api/v1/now-playing/hooks` with an `https` url has the server post it there
with the next ten minutes of notes, for push notifications. What you watch is never readable by another web site and
nothing about it is saved. The [libraries](https://github.com/cmgfender/factrack#show-factrack-in-your-app) have a
`Follower` that keeps a smooth clock between reports (SPEC 10.2). Plain folders have no players to follow.

Apps don't need this server at all to show Factrack: the [libraries](https://github.com/cmgfender/factrack#show-factrack-in-your-app)
read the community directly by default, and take `source: "server"` or `"both"` plus this server's address to use it.

For Plex, both notes routes accept `?version=N` for the zero-based position in the scanned Plex `Media` array. A split film occupies one position. Unavailable and optimized copies retain their positions and return 404 when requested. Refresh the library after changing copies. Without `version`, the first available file supplies the timing. This choice controls notes served to the player. Plex manages its own subtitle menu.

When Plex reports a unique active Media ID for a title with multiple copies, Now Playing returns its zero-based `media_version` and a versioned `notes_url`. Follow that URL to use the same copy as the viewer. If the selection is ambiguous or the scan predates this information, the unversioned behavior applies. Refresh the library after upgrading to populate the IDs. During the first Plex scan, a Now Playing response can include `reading: true` with an empty session list. Retry on the next poll. Hooks and event streams wait for the session to be identified.

Interactive docs at `/api/docs`. The `…/generate` endpoints above also live at `/api/v1/media/{library}/{item}/generate`.
Jellyfin (Webhook plugin) and Emby can call `/api/v1/media/webhook?kind=jellyfin|emby&key=…` (Settings shows it)
for new titles. Radarr, Sonarr, Seerr, Tautulli and Bazarr call `/api/v1/apps/webhook?key=…`
([what each adds](#works-with-the-apps-you-already-run)). Plex Pass owners can add a Plex webhook to get tracks for new titles right away:
copy its address from **Settings** (it ends in a secret `?key=…`, so strangers can't trigger work) into Plex under
Settings > Webhooks. Upgrading from 0.3.1 or earlier? Copy the address again, because the old one without a key is
now refused.

## How facts are made

1. Reads the movie's own English subtitles: a file next to it, a text track inside it, or the subtitles Plex downloaded
   for it. That's the timeline facts get pinned to.
2. Gathers sources: the Wikipedia article (found exactly via the IMDb ID) plus any text files you add.
3. Asks an AI for facts. Every fact must quote a subtitle line and copy its evidence word for word from a source.
4. Code throws out any fact whose quote isn't in the subtitles or whose evidence isn't in the source.
5. A second AI pass fact-checks each fact against its evidence and drops anything unsupported.
6. Writes the track, a `.srt` of facts next to your video, and a report of what was kept and dropped and why.

## Try it

```bash
pip install git+https://github.com/cmgfender/factrack-server
export ANTHROPIC_API_KEY=...   # or see "Other AI providers"

factrack generate \
  --subs "/mnt/user/media/Movies/The Shawshank Redemption (1994)/The Shawshank Redemption (1994).en.srt" \
  --imdb tt0111161 --title "The Shawshank Redemption"
```

This writes `The Shawshank Redemption (1994).zxx.srt` next to the video. In Plex, refresh the movie's metadata, then
pick the extra subtitle track. Plex can't give a subtitle file its own name, so apps name it after the language code:
the Plex app shows "No linguistic content" (`.zxx`, facts only) and "Uncoded language" (`.mis`, dialogue and facts),
Plezy shows ZXX and MIS, and some apps say Unknown. The codes aren't real languages, so they never replace real subtitles.
Read `tt0111161.report.txt` to see every fact, its evidence, and what was rejected.

Use `--out ./out` to write somewhere else while testing.

### Extra sources

Save any page's text to a `.txt` file and pass it with `--source`, for example an interview or a magazine article.
An optional first line `URL: https://...` records where it came from. Don't use IMDb or other trivia sites: the
community doesn't accept them as proof, so facts that rest on them can't be shared.
Facts are always rewritten in the AI's own words, never copied.

## Where facts come from

By default the server reads the shared repository, `cmgfender/factrack`. In **Settings > Advanced settings > Community facts** you can:

- **Change the default** to a fork, your group's repository, or a mirror (any host serving the same `dist` files).
  Leave it empty to go back. Shared facts go to whichever repository is the default.
- **Add more repositories.** They are read after the default, in order. Each adds the facts the ones before it
  don't have, fitted to your copy of the film using its dialogue. Switch one off, remove it, or make it the default.
- **Read a private repository.** Add a GitHub token (fine-grained, read-only Contents). It is sent to GitHub hosts
  over HTTPS only, never to a mirror or another host.

## Your facts and the community's

A title shows two layers, merged each time it's used:

- **The community's facts**, read fresh from the repositories (cached for an hour). They are never copied onto your
  server, so new facts and fixes from the community reach you on the next scheduled check.
- **Your layer**: facts written here (by you, the AI or an import), your edits of community facts, and the community
  facts you hid. It lives in `tracks/{title}.json` and `tracks/{title}.layer` in the settings folder, and a
  repository never changes it.

Community facts lead the ranking, your facts fill the gaps, and a fact of yours that says the same thing as a
community fact is left out. On a title's page:

- **Share with the community** appears when you have saved facts to contribute. Use **Share on GitHub** beside
  one fact or **Review & share** for the group. Opening a draft sends the fact, timing and first eligible proof
  to GitHub. All sources stay in your local copy. If a proof quote exceeds 400 characters, shorten it to the
  sentence that backs the fact. Check any pair flagged as a possible duplicate. Sign in, review the draft and
  confirm the licence before submitting. Each part creates a separate issue that may be public. If a draft is too long, copy the supplied
  text into the **Notes** box. The community checks submissions before adding them.
- **Import facts** lets you paste facts or start with a template. **Check facts** previews additions, updates,
  repeats and problems. You can save the valid facts and fix the rest later. Matching IDs update existing facts.
  To replace the whole local set, fix any problems first. Open **Replace all local facts instead** and select
  **Review replacement** to compare the totals. **Keep current facts** cancels. The previous set is backed up
  when you confirm. Community facts stay in place.
- **Send to Plex** writes the subtitle files now. With *Show new AI facts automatically* off in Settings,
  new AI facts wait there as *Ready to review*.
- **More > Replace unchecked drafts** requests new drafts. Factrack keeps facts you wrote, imported or checked and
  corrections saved since the server began recording edits. Older unchecked corrections may look like untouched drafts.
  Use **Find more** to keep every fact, or **Backups** to restore a previous version.
- **Settings > Advanced > Backup** downloads everything (settings, your facts, each title's status) as one file, and puts
  it back on this server or another. It leaves out sign-ins and keys unless you tick them, which needs a password set.
- **More > Backups** lists earlier versions of your facts (saved before the AI rewrites them or an import replaces them). **Restore** puts one
  back and keeps the current facts as another backup.

Settings > Advanced settings > *Schedule* > *Scheduled check* sets how often the server looks for new titles and new community facts (every
hour to once a week, starting at an hour you pick).

## Other AI providers

| Provider | Settings |
| --- | --- |
| Claude (default) | `ANTHROPIC_API_KEY`; optional `FACTRACK_MODEL` (default `claude-opus-5-5`), `FACTRACK_EFFORT` |
| Gemini (Google) | `FACTRACK_PROVIDER=gemini`, `GEMINI_API_KEY` (from aistudio.google.com); optional `FACTRACK_MODEL` (default `gemini-4-carbon`) |
| Any OpenAI-compatible API (OpenAI, OpenRouter, LM Studio, vLLM) | `FACTRACK_PROVIDER=openai`, `FACTRACK_BASE_URL`, `FACTRACK_MODEL` (default `gpt-6.2-sol` on OpenAI itself), `FACTRACK_API_KEY` |
| Ollama | `FACTRACK_PROVIDER=ollama`, `FACTRACK_MODEL=llama3.1:70b`, optional `FACTRACK_BASE_URL=http://unraid:11434/v1` |

Local models invent more facts and are worse at copying evidence exactly, so expect more rejected facts.

When Google or OpenAI retires a model, a saved setting that still names it moves to the replacement the next time the server starts, and the log says so (for example `gemini-2.5-pro` becomes `gemini-4-carbon`, `gpt-5` becomes `gpt-6.2-sol`). A retired `FACTRACK_MODEL` is swapped the same way, with a warning to update it.

### Research on the web too

By default the AI writes facts only from the title's Wikipedia article. Settings > *Research on the web too* also
gives it up to 5 more articles: the ones Wikipedia cites, and (with Claude or Gemini) what their web search finds.
The proof rules don't change:

- The server fetches each page itself, and a fact is kept only if its proof quote is found word for word in that
  page's text. The proof links to the page and records the day it was read.
- IMDb and other trivia sites are never read (the community doesn't accept them as proof), nor Wikipedia mirrors,
  social media or video sites. One page per site.
- Only pages on the public internet: an address that leads to your home network, at any redirect, is refused.

It costs more per title, because the AI reads more.

## Options

`factrack generate --help` lists everything. Useful ones: `--max-notes 20`, `--min-gap 60` (seconds between facts),
`--no-verify` (skip the fact-check pass), `--lang zxx` (subtitle language code), `--source FILE` (repeatable).

## Development

```bash
pip install -e '.[dev]' -c constraints.txt && pytest           # unit tests, offline
python -m playwright install chromium
python tests/e2e/run_e2e.py /tmp/e2e        # whole product in a real browser, screenshots in /tmp/e2e/shots
factrack serve                              # web UI on :8642 with settings in ./data
```

The end-to-end test uses real video files (made with ffmpeg) and a simulated Plex, Wikipedia, community repo and AI.

## FAQ

**What is the Factrack server?**
A free, open-source, self-hosted server that adds facts to the movies and shows in your library. Every fact
carries its proof (the exact source passage and a link), and facts reach any player as an extra subtitle track.

**How do I install it on Unraid?**
Open **Apps** in the Unraid web UI, search for **Factrack** and click **Install** ([its Community Apps page](https://ca.unraid.net/apps/factrack-1cw3r1v1aerls7)). Point **Media** at the share your
media server uses (read/write), apply, and open the WebUI on port 8642. The setup wizard does the rest.

**Can I run it without Unraid?**
Yes. Any machine with Docker works, amd64 or arm64: see [Run it](https://github.com/cmgfender/factrack-server#run-it-on-unraid-or-any-docker-host). It's one
container with no database server.

**Does it need Plex Pass?**
No. New titles are found by asking your media server every 10 minutes. A Plex webhook (a Plex Pass feature) only
makes it faster.

**Do I need an AI key?**
No. Community facts are free and need no key. An AI key (Claude, Gemini, any OpenAI-compatible API or Ollama) only
lets the server write facts for titles the community hasn't covered, within daily and monthly limits you set.

**Why can't I find the Factrack subtitle track?**
Check that the server's media folder is the same share your media server uses, with read/write access, and that the
Plex library uses local media assets. Then refresh the title's metadata. Plex can't name a subtitle file, so apps
show it by its code: "No linguistic content" (ZXX) is facts only, "Uncoded language" (MIS) is dialogue and facts.
**Settings > Check setup** says what to fix.

**Which subtitles does it need?**
Text English subtitles for each title: a `.srt` next to the video, a text track inside it, or ones Plex downloaded.
If a rip only has picture subtitles (Blu-ray PGS, DVD VobSub), Factrack can't read the words, but it can use the times
they appear to place community facts. When those times don't clearly match, it asks for a text file instead of guessing.
The AI and the dialogue + facts track always need text.

**Is there an Apple TV app?**
Yes, in beta. [Factrack for Apple TV](https://github.com/cmgfender/factrack-server#the-apple-tv-app) shows facts as pop-ups over your Plex library.
It's a separate app with a subscription, also when you use your own server. The server itself works with any player.

**Is it free?**
Yes. The server is MIT-licensed, with no accounts, ads or tracking, and everything stays in your settings folder.

## Support the project

The Factrack server is free and open source. If it's useful to you, you can support it on
**[Patreon](https://www.patreon.com/cw/charleschuckcharlie)**. Support pays for development time and the tools behind
it, so the server stays free and independent. Not able to give? A GitHub star, a bug report, or a fact added or fixed
in the [community](https://charleschuckcharlie.com/factrack/community) helps too.

## How Factrack is made (AI disclosure)

Factrack is written with the help of AI coding assistants (Anthropic's Claude), directed and reviewed by its
maintainer, who decides what ships. Commits made with an assistant say so in their `Co-Authored-By` line. Every change
passes the test suite and an end-to-end run in a real browser before an image is published, and the code is open
source, so all of it can be read and checked.

## Help and problems

- **Something broke?** Open **Settings > Check setup**, press **Download diagnostics** (it leaves out your tokens and
  keys) and attach the zip to a [new issue](https://github.com/cmgfender/factrack-server/issues/new/choose). The log
  is `logs/factrack.log` in the settings folder.
- **A fact is wrong?** Edit or delete it on the title's page (that changes only your server). To fix it for everyone,
  use [Report a wrong fact](https://github.com/cmgfender/factrack/issues/new?template=wrong-note.yml).
- **A security problem?** Please report it privately: see [SECURITY.md](https://github.com/cmgfender/factrack-server/blob/main/SECURITY.md).
- **Anything else:** help@charleschuckcharlie.com for help, info@charleschuckcharlie.com for everything else.
- **Unraid:** [the Community Apps listing](https://ca.unraid.net/apps/factrack-1cw3r1v1aerls7) links here; the template is [`unraid/factrack.xml`](https://github.com/cmgfender/factrack-server/blob/main/unraid/factrack.xml) and
  the repository profile is [`ca_profile.xml`](https://github.com/cmgfender/factrack-server/blob/main/ca_profile.xml).

## License

MIT. Community facts are CC BY-SA 4.0 (see the [Factrack repository](https://github.com/cmgfender/factrack)).

The Docker image is built on the official Python image and holds a small FFmpeg made from Debian's source for it, each
under its own license (FFmpeg: LGPL 2.1 or later). Python's source is at
[hub.docker.com/_/python](https://hub.docker.com/_/python), FFmpeg's at
[sources.debian.org](https://sources.debian.org/src/ffmpeg/), and how it is built is in
[`docker/build-ffmpeg.sh`](docker/build-ffmpeg.sh). The image names the exact version and holds the license in
`/usr/local/share/doc/ffmpeg/`.

When it researches on the web, factrack-server names itself
(`factrack-server/<version> (+https://github.com/cmgfender/factrack-server)`) and skips pages a site's robots.txt
asks it not to read.

Factrack is an independent project, not affiliated with or endorsed by Plex, Jellyfin, Emby, Unraid or any studio
or TV channel. Their names are used only to say what Factrack works with.

