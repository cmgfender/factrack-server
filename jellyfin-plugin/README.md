# Factrack for Jellyfin

Facts about the film or episode you're watching, at the moment they matter. This plugin adds them to your library from
inside Jellyfin, with no Factrack server.

It reads the [Factrack community](https://github.com/cmgfender/factrack), times each title's facts to your own copy
using its subtitles, and writes two subtitle tracks next to the video:

- `Film.Factrack.zxx.srt`: the facts
- `Film.Subtitles + Factrack.mis.srt`: the dialogue with the facts under it

While something plays, open the subtitle menu and pick one. Jellyfin 12 calls them **Factrack** and **Subtitles +
Factrack**; Jellyfin 10.11 shows **Factrack.zxx** and **Subtitles + Factrack.mis**.

## Install

You need Jellyfin 12, or 10.11. Each has its own zip. With the wrong one, Jellyfin's plugin page says *Not Supported* or
*Malfunctioned*.

1. In Jellyfin's data folder, open `plugins` and make a folder named `Factrack`.
2. Unzip the file for your Jellyfin into it.
3. Restart Jellyfin.

The first check starts by itself about half a minute later. To see how it's going or change anything, open
**Dashboard → Plugins → Factrack**.

## Good to know

- **When it runs.** Every 6 hours, about a minute after a title is added or changed, and when you save the settings. If GitHub
  can't be reached, it tries again after 15 minutes.
- **A title needs English subtitles**, inside the video or as an `.srt` beside it, because the facts are timed by what is
  said. The picture subtitles of a Blu-ray or DVD work too when the times they appear clearly match. The first time,
  can mean reading the whole video, so those titles come last, and that never starts while someone is watching. When
  nothing matches, the settings page says so instead of guessing.
- **Not for this one?** On the settings page, open the list of titles and press **Leave alone** next to a film or show.
  Its facts go away until you add them again.
- **Nothing changes under a viewer.** While someone has a title open, its files stay as they are. They catch up within
  about a minute after everyone stops watching.
- **Your files are safe.** The plugin keeps a receipt of what it wrote. It never replaces or removes a file that it
  didn't write, or that someone edited since.
- **Facts come on by themselves?** Jellyfin does that for people with the subtitle mode *Default*, and for people with
  *Smart* or *Always* who haven't chosen a language. The settings page says who they are. To choose for yourself, open
  your user settings, then **Subtitles**, pick a preferred language, and any mode but *Default*. Titles with
  an English `.srt` of their own beside the video keep starting with that one.
- **Read-only library?** The files are kept in Jellyfin's own data folder and show up the same way.
- **You already run a Factrack server?** Titles it writes for are left alone. One of the two is enough.
- **Private.** Your library's titles aren't sent anywhere as a list. GitHub sees requests for the facts of the titles
  that have some, as with any download. Nothing is generated: every fact comes from the community.
- **Something wrong?** The bottom of the settings page has details to copy into a bug report. They name none of your
  titles, files or people.
- **To remove it**, uninstall it in Jellyfin. That takes its files away too. (Deleting the plugin's folder by hand
  doesn't, so turn off **Add facts to my library** and save first.)

## Build

The version is in `Directory.Build.props`. Its last part is added per build: 11 for Jellyfin 10.11, 12 for Jellyfin 12.
To release, raise it, say what changed in `CHANGELOG.md`, and push a tag such as `v0.1.0`: GitHub builds both zips and the
catalog entry, and Jellyfin offers the update.

```sh
./pack.sh                                             # dist/: both zips and the catalog entry (.NET 10 SDK, Python 3)
dotnet test tests/Jellyfin.Plugin.Factrack.Tests      # needs a checkout of cmgfender/factrack beside this repository,
                                                      # or FACTRACK_VECTORS set to its tests/vectors
```

The code in `Format/` follows the [Factrack spec](https://github.com/cmgfender/factrack/blob/main/SPEC.md) and passes
its shared test vectors. A change to how facts are timed has to be made in the other Factrack libraries too.

This source is MIT, like the rest of Factrack. The built plugin links to Jellyfin's libraries, so the zips are covered
by the GPLv3.
