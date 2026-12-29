# Factrack for Kodi

Shows facts about the film or episode you are watching in a card over the video, at the moment each one belongs to.
It needs no server: facts come from the open Factrack community. If you run a Factrack server, type its address in the
add-on's settings and you get that server's facts too.

Kodi also shows the subtitle files a Factrack server writes beside your videos, like any player. Use the add-on when
you would rather have a card than a subtitle line, or when you have no server.

## Install

1. Download [service.factrack-0.1.0.zip](https://github.com/cmgfender/factrack-server/releases/download/v0.8.0/service.factrack-0.1.0.zip).
   (To make it yourself, run `./build.sh`: it fetches the Factrack Python library, one file, and packs it in.)
2. In Kodi: **Settings › Add-ons › Install from zip file**, and pick the zip. Kodi asks you to
   allow add-ons from unknown sources the first time.
3. Play something. Facts appear by themselves.

If a Factrack server has written its subtitle files beside a video, Kodi turns the **Factrack** subtitle track on by
itself and the facts show as subtitles. The add-on then stays quiet, so you never see a fact twice. Pick another
subtitle track, or turn subtitles off, to get the card.

## Which title is playing

Kodi's own library says which film or episode it is. For a file that isn't in the library, the add-on reads the
IMDb ID from the file or folder name (`{imdb-tt0133093}` or `[imdbid-tt0133093]`) or from the `.nfo` beside it.
Without an ID it shows nothing: a name alone could be the wrong film.

## Timing

With a subtitle file beside the video (`Film.en.srt`), each fact is timed to that copy's own dialogue, as a Factrack
server does it. Without one, facts keep the times of the copy they were written on, moved to your copy's cut where
its running time says which cut it is. On a copy that differs a lot they can be a few seconds off, so put subtitles
beside the video when you can.

## Settings

- **How many facts**: Light, Medium or Heavy.
- **Show facts that give away what happens later**: off unless you turn it on.
- **Where on screen**: top or bottom.
- **Server address**: optional, for your own Factrack server.

## Privacy

To fetch a title's facts the add-on asks GitHub (or your server) for that title's file by its IMDb ID. Nothing else
leaves Kodi, and nothing is stored.

## Known limits

- The card is laid out for Kodi's default skin (Estuary). On other skins the text may sit differently.
- Streams from add-ons (`plugin://`) show facts only when the add-on tells Kodi the title's IMDb ID.
- Subtitles inside the video file aren't read for timing, only files beside it.
