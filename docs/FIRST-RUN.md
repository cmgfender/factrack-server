# First run on your own server

A checklist for the first real test, start to finish, with what you should see at each step. If something doesn't
match, the step says where to look.

## Before you start

- **Your media** in one of these places. Plex is the tested one; the others are experimental for now:
  - **Plex** (recommended)
  - **Jellyfin** or **Emby** (experimental)
  - **Just folders of video files**, no media server at all (experimental). Factrack works out each title from its
    name, its `.nfo` file or an online lookup, and you can fix any it gets wrong.
- At least one movie that has English subtitles. Text ones work best: a `.srt` next to the file, a text
  track inside it, or subtitles your media server downloaded (in Plex: play the movie, Subtitles > Search). Picture
  subtitles from a Blu-ray or DVD rip can often time community facts too.
- **The Shawshank Redemption** in your library makes the best first test: the community has checked facts for it.

## 1. Start it

```bash
docker run -d --name factrack -p 8642:8642 \
  -v /mnt/user/media:/media \
  -v /mnt/user/appdata/factrack:/config \
  ghcr.io/cmgfender/factrack-server:latest
```

Use the same media folder your media server uses (or the folder your videos are in), without `:ro`: the server writes subtitle files next to the videos.

**You should see** the setup wizard at `http://YOUR-SERVER:8642`. If the page doesn't load: `docker logs factrack`.

## 2. Setup wizard

1. **Where is your media?** Pick Plex, Jellyfin, Emby or Media folders (all but Plex are marked Experimental).
   - Plex: sign in with Plex and pick your server.
   - Jellyfin: enter its address, then use the Quick Connect code (Dashboard > Quick Connect must be on) or your
     username and password.
   - Emby: enter its address and sign in with your username and password.
   - Media folders: browse to the folders inside `/media` that hold your movies and shows.

   Inside Docker, a server's LAN address works; `localhost` doesn't. Factrack reads one place at a time; you can switch to another later in Settings.
2. Pick your movie library. The wizard suggests the folder mapping; it should show your movies as found. In Plex,
   make sure the library uses local media assets, so it picks up the subtitle files Factrack writes. With media
   folders, any title Factrack couldn't work out says so in the Library; open it and use **Fix match**.
3. Facts: start with **Community facts only** for the first test, so you see facts without spending anything.
4. Make a track for one title from the wizard (pick Shawshank if you have it), then **Finish setup**. Leave **Add facts to all matching titles** ticked to fill the rest of your library in the background, free.

**You should see** the library page with a **Check setup** box at the top and a card with your next step. **How to watch** in the menu shows where facts appear and how to turn them on. Everything green, or only yellow, means
ready. Each red line says what to fix. The line for the Factrack community should list the titles it has (Shawshank is
one of them).

## 3. Watch

1. In any Plex, Jellyfin or Emby app (or any player that reads `.srt` files next to the video), play the movie and
   open the subtitles menu.
2. Pick the extra track. Plex can't give a subtitle file its own name, so apps name it after its language code:

   | Track | Plex app shows | Plezy shows | Other apps |
   |---|---|---|---|
   | Facts only (`.zxx.srt`) | No linguistic content (SRT External) | ZXX | the code, or Unknown |
   | Dialogue and facts together (`.mis.srt`) | Uncoded language (SRT External) | MIS | the code, or Unknown |

   Jellyfin lists them as **Factrack** and **Subtitles + Factrack**. Emby shows **(SRT)** with `Factrack.zxx` or
   `Subtitles+Factrack.mis` in small print under it.

   Factrack uses these codes because they aren't real languages, so its tracks never replace your real subtitles.
   You can change both codes in Settings > Advanced settings > Subtitle tracks, and the server's title pages show the names for your codes.

**You should see** facts starting with ⓘ, each a few seconds after the line it's about. On Apple TV and some smart
TVs, the Plex app may need the subtitle style set to show the whole line.

If the subtitle isn't in the menu: media servers pick up new subtitle files when they refresh the movie. The server
asks them to; if it hasn't, open the movie's ⋯ menu in Plex and choose *Refresh Metadata* (in Jellyfin or Emby,
*Refresh metadata*), and in Plex check the library has *Use local assets* on.

## 4. Try the choices

- Settings > How many facts: switch Light, Medium, Heavy or Maximalist. The subtitle files are rewritten straight away. Maximalist also has the AI write facts for any stretch of dialogue without one (2 minutes by default), using your AI limits; the title page shades those stretches and has a Fill the gaps link.
- Settings > Show spoilers: hides or shows facts that give something away. New installs start with it off unless you tick it in setup.
- Open a title in the Factrack library to read every fact with its proof, edit one, hide a community fact, share
  yours (**Review & share**), or paste in facts an AI wrote (**Import facts**). See "Your notes and the community's"
  in the README.

## 5. Then try the AI (optional)

Pick a provider in Settings > AI facts, press **Test AI connection**, and set *When the AI writes facts* to **Only when I ask**.
Open a title without facts and press **Get facts**. Settings shows what it used today and this month.

## If something's wrong

Open **Settings**, press **Download diagnostics** under Check setup, and attach the zip to a [new issue](https://github.com/cmgfender/factrack-server/issues/new/choose). It has the server's logs,
your settings with every token and key removed, a fresh setup check and each title's status. It never contains
subtitles, facts, tokens or keys.

The logs are also in your settings folder, at `logs/factrack.log` (for example
`/mnt/user/appdata/factrack/logs/factrack.log`), and `docker logs factrack` shows the same lines live.
