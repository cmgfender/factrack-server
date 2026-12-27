# Factrack server 0.7.0 release checks

With the v0.7.0 tag checks enabled, 1,704 tests and 10 subtests passed, with one skipped. All 62 browser checks passed on the same code. The package, Settings card, Unraid change list, README image pin and [release notes](../../releases/v0.7.0.md) agree.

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

## A fourth round

- 165 rounds of requests, watchers and big jobs timed to clash with each other.
- A disk that fails at any step, and about 330 power cuts at every point where a file is written, each followed by a restart.
- 20 days of real community changes replayed on a running server with 680 titles. Each day ends with exactly the files a new server writes.
- Every key and token the server holds, looked for in logs, messages, backups, the diagnostics file and API answers.
- An idle server, watched for anything that would keep a disk awake.
- About 3,700 API answers compared with what `/openapi.json` promises.
- About 950 random renames, upgrades, changes of settings and restores beside the owner’s own subtitle files. None of those files was changed or lost.
- The update from 0.6.1 with a title that shows no facts and the owner’s own `Film.srt` beside it, in 12 variants.
- 6,500 made-up films through the server and the Python, JavaScript, Dart, Swift and C# versions of the timing code: no difference. 18 of them are now shared test cases.
- The finished Docker image under about 800 random events on media folders and on Jellyfin, each time compared with a brand new server: no difference.
- About 3,200 small breaks made in the new code on purpose, one at a time, to see if a test notices. The ones that matter and went unnoticed now have tests.

This found 14 more faults, all fixed: the password in a fact collection’s address showing in messages and the diagnostics file, subtitle files that a power cut left cut off counting as edited by hand, unfinished files left behind for good, votes alone not changing which facts a title shows, the scheduled check never running on a computer that is off at that time, some names of double episodes, a restored backup that marked files written since as edited by hand, facts brought back by a backup not showing in the player, a title that kept saying it had no English subtitles after the update, a failing drive reported as a plain server error, a network’s sign-in page taken for an answer from Wikidata, rare clashes when a folder is renamed or a subtitle appears at the moment a file is written, and API answers that differed from their description. The last one was new in 0.7.0 and never released: when a title showed no facts, Factrack could take the owner’s own `Film.srt` for its file and delete it. (0.6.1 could do the same in one rare case: a title showing no facts, after a Factrack track was given a real language code such as `en`. That is fixed too.)

One known gap is left. On a drive without hard links, a power cut within a few microseconds can leave an empty file that counts as edited by hand. **Use Factrack’s facts again** fixes it.

## Rounds five to nineteen

The rounds went on until one found nothing. They found 62 more faults, all fixed. Rounds eighteen and nineteen found none, apart from a very long word in a title that made the page too wide.

What they did:

- Random events on several servers at once, with Plex, Jellyfin, Emby and media folders: titles renamed, upgraded, deleted and lost, sources and settings changed, backups restored, webhooks, AI jobs, outages. Each run was compared with a brand new server. The last 24 runs, about 5,300 events, showed no fault in the server.
- A library used for a long time with 0.6.1 (408 titles), updated to the final image, back to 0.6.1 and forward again. Nothing was lost.
- Odd answers from everything the server talks to: a GitHub token that ran out, a fact collection published nearly empty, Wikipedia error pages, a media server that is still starting or takes five seconds for each answer.
- About 1,100 small breaks made in the code on purpose. The ones that matter and went unnoticed now have tests.
- Setup by four people at once, restarted halfway, with folders that aren’t connected, and by someone who has never seen Factrack.
- Contrast and labels on every page and dialog, in light and dark. Names full of markup, 4,000 facts on one title, a 320 pixel wide phone, IPv6, a server behind a sub-path, and four stops of the container in the middle of a job.
- Two more readings of all the code that changed, the last one line by line.

The faults that mattered most:

- Titles lost their facts when a GitHub token ran out or a collection was published nearly empty.
- A replaced or second copy of a film without subtitles showed its facts at the times of another copy.
- Facts were not put right after going back to an earlier media source, or on the same film in another library.
- Setup went on with an empty library when the container was restarted halfway.
- `factrack generate --lang en` wrote over a film’s own subtitles.
- A slow media server held up a long job with every title.
- The red button that starts the AI without a limit had red words on red.

## Three last passes

- **The release itself.** The merges give exactly the tested files. The image was built from the final code with the release’s own steps: it starts, updates and answers, and has no known serious security problems that a fix exists for. The libraries for Python, JavaScript, Dart and Swift pass their own tests. The player library was built and tested on a Mac.
- **What people get.** 408 titles were updated from a long-used 0.6.1 on the final image: no setting, fact, hand-edited file or paired device was lost. Every button the release notes name exists, and the speed in them was measured again.
- **The interface.** The Library and Settings fixes from [the interface review](../../server-ui-review-2026-12-26.md) were combined with this version’s pages. The review’s own walkthrough passes on the result at five widths, from a small phone to a desktop.
- **The Jellyfin preview** was built and installed on a real Jellyfin 12.4 server, and tried with the community and with a 0.7.0 server.
- **Random events** with new starting points: 15 runs, about 2,000 steps. Nothing was wrong.

## Speed

| | 0.6.1 | 0.7.0 |
| --- | --- | --- |
| First setup of 8,180 titles | 5,606 left after 6 min 43 s | done in 56 s |
| 680 titles on a quarter of a processor core and 256 MB | 3 min 16 s | 1 min 58 s |
| Questions to the disk for each title in the scheduled check | 20 | 9 |
| The full list of titles | 0.31 s | 0.18 s |

With a media server that takes five seconds for each answer, 300 titles took 19 seconds on Plex and 24 on Jellyfin. Before the fix, 137 were still waiting after 50 seconds. The most memory the small machine test used was 99 MB. With only 128 MB it took 1 min 52 s.

## Not covered

A rip of a real Blu-ray or DVD, the Plex app on a real TV, a real Raspberry Pi or NAS, a real Unraid server, and a real Discord channel. The most damage left is in files that hold only the second half of a film, copies with scenes cut out and copies with adverts left in.
