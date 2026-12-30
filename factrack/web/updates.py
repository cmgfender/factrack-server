"""Short, user-facing highlights for Settings, newest first.

Prepend an entry with each release. Keep the previous entry for people
who skipped it. Use local links so the card works on an offline server.
"""

HIGHLIGHTS = (
    ("0.8.1", (
        ("Closer to the scene.", "Facts fit faster. Now playing follows short seeks while paused and corrects gradual drift.", "/now"),
        ("The right episode.", "Sonarr and Bazarr updates stay with the right show, even when both files are named S01E01.mkv.", "/settings#other-apps"),
        ("Fresh dialogue.", "Replace a movie or change subtitle tracks and Factrack checks for new dialogue on the selected cut.", "/"),
        ("Fewer stale alerts.", "When a title recovers before a notification goes out, Factrack leaves it off the list.", "/settings#notify"),
        ("Safer restarts.", "A normal shutdown saves pending matches and title status. Paired phones can still connect when the settings disk is full.", None),
    )),
    ("0.8.0", (
        ("Works with more of your apps.", "Radarr, Sonarr, Seerr, Tautulli and Bazarr share one address, with any media server.", "/settings#other-apps"),
        ("Messages where you want them.", "Notifications also go to Telegram, Slack, Pushover, Gotify, Apprise and private ntfy topics.", "/settings#notify"),
        ("Home Assistant and Kodi.", "See the fact on screen in Home Assistant, or in a card over the video in Kodi. Both install separately.", None),
        ("The right cut.", "In Jellyfin and Emby, Now playing follows the version each person is watching.", "/now"),
        ("Safer restores.", "A restore that can’t finish puts everything back as it was.", None),
    )),
    ("0.7.0", (
        ("Turn on facts in Plex.", "A button on each title’s page turns facts on for it, or for a whole show.", "/"),
        ("More titles.", "Blu-ray and DVD rips with picture subtitles can show facts, and new titles no longer get stuck waiting.", None),
        ("Easier setup.", "Paste your server’s address from the browser. Folder permission problems say what to change.", None),
        ("Notifications and backups.", "Hear when facts are ready or something needs you, and back up everything to one file.", "/settings#notify"),
        ("Runs on small machines.", "Big jobs use about a third of the processor time and carry on after a restart or an outage.", None),
    )),
    ("0.6.1", (
        ("Posters.", "Your library, title pages and Now playing show posters from your own media server.", "/"),
        ("Shorter title pages.", "Facts are a short list you open one at a time, and the Library keeps your place.", "/"),
        ("Renames and upgrades.", "A renamed or replaced video keeps its facts, and old subtitle files are cleaned up.", None),
        ("Daily shows and anime.", "Files named by date or by number alone are listed under their show.", None),
        ("Steadier.", "Over 50 fixes: display changes survive a restart, and a full disk no longer stops the server.", None),
    )),
    ("0.6.0", (
        ("How to watch.", "See where facts appear, which subtitle track to pick and how to follow along on your phone.", "/watch"),
        ("Easier setup.", "Setup suggests titles that are ready, asks about spoilers and can add free facts to every match.", None),
        ("Better timing.", "Facts line up with more translated, doubled and mismatched subtitles.", None),
        ("Safer sign-in.", "Wrong passwords from one visitor no longer lock out everyone behind a reverse proxy.", None),
        ("Apple TV app in testing.", "Factrack for Apple TV is in beta on TestFlight. The link is in the server’s README on GitHub.", None),
    )),
    ("0.5.3", (
        ("Keep your edits.", "Replacing drafts keeps reviewed notes and your corrections. An incomplete import can’t replace your notes.", None),
        ("See what will play.", "Open a title to see which notes match your playback settings.", "/"),
        ("Check usage first.", "Community-only jobs stay that way, even if a limit resets while they wait.", "/settings#ai"),
        ("Now playing.", "You’ll see “Syncing…” while the countdown waits for a fresh position from Plex.", "/now"),
    )),
    ("0.5.2", (
        ("Share notes on GitHub.", "Open a title and choose Review & share to check saved notes and proof before submitting.", "/"),
        ("More accurate timing.", "Facts follow dialogue split across subtitles and account for scenes missing from shorter cuts.", None),
        ("Now playing.", "Follow the screen you picked, even when two people watch the same title.", "/now"),
        ("Easier setup.", "See community matches and note counts, or preview notes you already have.", None),
    )),
    ("0.5.1", (
        ("Faster Library.", "Search while titles load, even on your first visit.", "/"),
        ("Translated subtitles.", "Facts stay closer to the right scene when names repeat.", None),
        ("Now playing.", "The countdown follows your playback speed. Pause to see when the next fact appears.", "/now"),
    )),
    ("0.5.0", (
        ("Community matches.", "See which titles have notes, which you can add and which are ready to watch.", "/"),
    )),
)
