# Factrack server 0.7.0 release checks

With the v0.7.0 tag checks enabled, 1,313 tests and 10 subtests passed, with one skipped. All 59 browser checks passed on the same code. The package, Settings card, Unraid change list, README image pin and [release notes](../../releases/v0.7.0.md) agree.

## What changed since 0.6.1

- The server ran against real Jellyfin 12.4, 10.11 and 10.10, Emby 4.10, Plex 1.43, Radarr, Sonarr, Bazarr and ntfy servers, with made-up films and real community facts. A first setup on a real Jellyfin ended with a fact on screen at the right second in Jellyfin’s own player.
- Updates from 0.4.0, 0.4.12, 0.4.31, 0.5.3 and 0.6.1 kept settings, password, facts and hand-edited files.
- Internet, power, disk space and the media server were each cut in the middle of a big job. Every title got its facts afterwards without help.
- Subtitles were damaged in six ways (another film, another episode, half a file, scenes cut, adverts added) on 72 titles at a time, in three rounds. Facts at the wrong moment went from 562 in 0.6.1 to 87. Undamaged subtitles gave none.
- The whole community job on an 8,180-title library took 17 seconds of processor time, against 52 in 0.6.1, and wrote 26 MB, against 150.
- The Docker image was built for PC and Raspberry Pi. In an emulator the Raspberry Pi one did a whole job, and all its files were the same as the PC one’s.

## Deeper checks before the release

- Picture subtitles: 30 made-up Blu-ray and DVD style files, with other languages and commentary beside the English ones. Every fact was within 0.02 seconds of its moment. Subtitles of another film with the same length were refused 8,456 times out of 8,456.
- An install from the Unraid listing on a share made of two disks, with plain folders and with Jellyfin.
- 408 titles from 0.6.1 to 0.7.0, back, and forward again. Facts, edits, hand-edited files, password and paired devices were the same each time. 25 titles had lost their subtitles just before the update; their facts kept their times.
- Hours of random events on several servers: titles added, renamed, upgraded and deleted, subtitles arriving late or synced again, community corrections, outages, power cuts, shares going away. Every few minutes the files were compared with what a brand new server writes for the same library. This found ten faults, all fixed, and the runs were repeated on the fixed code.
- The Apple TV app’s own library, both the current version and the next one, against a running server on Plex, Jellyfin and plain folders.
- Every address of the server without the password, once one is set.

## More checks, from other angles

- 28 awkward file names (very long, accents, emoji, other alphabets, quotes, line breaks), and the same random events on exFAT and NTFS drives.
- About 25,000 junk requests, a community source that sends damaged and hostile facts, 300 damaged or hostile backup files, and 915 attempts to get past the password. None got in, and nothing was written outside the settings folder.
- 60 people browsing at once, and a library of 30,000 titles: about 240 MB of memory, and the **Library** page opens in 2.3 seconds on a simulated slow phone.
- The subtitle files of all 680 community titles at all four amounts, read line by line. Every fact was word for word and within a second of its moment, none overlapped, and no line of dialogue was missing.
- A year of clock changes in eight time zones, clocks set back, and a media server whose clock is behind.
- An accessibility check of every page, in light, dark and phone sizes and by keyboard. Every link and command in the README and the Unraid listing.
- A second reading of all the code that changed since 0.6.1.

This found nine faults, all fixed: names too long for the new Jellyfin and Emby track names, a title that lost its match while it waited, a match without a proper title, server errors for junk requests, damaged community facts, damaged backups and settings files, a server clock set back, a media server clock that is behind, and unclear errors from the `factrack` command.

## A third round

- The image on a processor type from 2006, and every program in the Raspberry Pi image checked for the Pi 5’s larger memory pages.
- 118 video and subtitle files of different formats, read the same as with 0.6.1’s full FFmpeg. 41,000 damaged MKV files, and videos still being copied.
- Firefox and WebKitGTK, the engine Safari uses: setup, editing, settings, backup, password and sign-in, at desktop and phone width.
- A stand-in AI that misbehaves in 22 ways: slow, unreachable, cut off, damaged characters, wrong shapes, facts its sources don’t say.
- About 500 random combinations of settings and edits, each compared with a brand new server on the same library.
- nginx and Caddy in front of the server, and a container with a read-only system, no extra rights and 160 MB of memory.
- Factrack installed again without its old settings folder, and two servers on one library.
- Known security holes in the image (Trivy and pip-audit): none that a newer version fixes, after pip was taken out of it. The release workflow was checked with actionlint.

This found ten more faults, all fixed: subtitles that arrived while a title was being read, a new install refusing every file of the one before, changes refused behind a common nginx setup, answers from “thinking” local AI models thrown away, a slow check of long AI sources, one bad community fact blocking every edit of a title, your own facts not coming back after a change of source, titles with an edited file queued again at every look, the folder picker, and **Backup** and **Notifications** hidden in a closed section.

## Not covered

A rip of a real Blu-ray or DVD, the Plex app on a real TV, a real Raspberry Pi or NAS, a real Unraid server, and a real Discord channel. The most damage left is in files that hold only the second half of a film, copies with scenes cut out and copies with adverts left in.
