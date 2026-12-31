# Kodi playback checks for 0.1.1

## Baseline

The 0.1.0 ZIP from [server 0.8.0](https://github.com/cmgfender/factrack-server/releases/tag/v0.8.0) passed its archive integrity check. The service, title helper, settings, English strings and manifest matched the server 0.8.1 checkout. The [server release run](https://github.com/cmgfender/factrack-server/actions/runs/52845639864) passed all four existing Kodi tests. They cover matching, subtitle names, fact selection and packaging without launching Kodi.

## Playback problems

- A stream with a known movie ID lost all facts when the player could not list its directory. Reproduced with simulated HTTP and plugin paths. The original loader attempted two NFO reads and one directory listing per stream. With a successful listing the same movie loaded one fact. With a listing exception it loaded none. Splitting the folder at the first slash before checking for a URL scheme made the test accept every nonempty folder.
- Session identity was just the path. A response from a previous play of the same video could still replace the current facts.

## Changes and checks

- Only browse ordinary file paths and local, SMB or NFS file shares. A directory error leaves the movie ID and runtime available for lookup. An unidentified stream stays silent.
- Number each playback session, including changes made while a title is playing. Discard old results, keep at most two lookups running and retain only the latest pending session. In a test with 50 starts the final selection was the only waiting lookup used.
- Look up the parent series for a Kodi library episode. Accept a separately identified series from a provider. Never use the episode's own IMDb ID as the parent. Read a series NFO in the current folder as well as the parent.
- Ignore forced, sign-only, commentary and Factrack subtitle candidates for dialogue timing. Recheck active subtitles while a note is due. Toggling a Factrack subtitle should hide a card and toggling it off should restore it.
- Refresh cards by both session and note. Wrap text, keep the review label visible, include a source when available and remove partially attached controls after a skin error.
- The old build pulled a moving SDK from another branch. Use the same client tested by this repository, include an explicit top-level directory and exclude caches and test assets.
- The first native playback run counted text from Kodi's new add-on prompt. The second read two rows of the seek indicator as a fact. Clear the setup prompt in the disposable profile and check words and bright pixels in the actual card region. Retain screenshots for review.

- A native Kodi 20.5 run displayed the right episode and source in the wrong position after moving the cards to the bottom. Read settings through a fresh add-on handle. Check the saved value in Kodi before playing the next episode and read the episode fact from the lower part of the actual frame.

## Local results

19 playback tests passed with simulated Kodi events, including a failed directory listing, the previous request finishing last, an unavailable server, movie and series tags, switching subtitle tracks and skin errors.

Checked the built ZIP with three snapshots of published community bundles from `cmgfender/factrack` on its `dist` branch. Used official English tracks with spoilers off and each reference runtime.

| Title | Light | Medium | Heavy |
| --- | ---: | ---: | ---: |
| The Matrix (1999) | 8 | 14 | 56 |
| The Dark Knight (2008) | 10 | 19 | 59 |
| Breaking Bad S01E01 | 4 | 8 | 59 |

All selected notes had a source and fit the line limit. Community tracks change over time. The counts check these snapshots only.

## Native playback

[PR #160](https://github.com/cmgfender/factrack-server/pull/160) records the exact workflow results. The Kodi workflow uses an isolated Linux profile, a generated video, a loopback HTTP source and synthetic notes. It opens the archive through Kodi's virtual filesystem and loads the extracted service. This does not test the complete remote-driven installation wizard, physical remotes, every skin or individual streaming providers.
