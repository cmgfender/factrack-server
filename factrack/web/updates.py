"""Short, user-facing highlights for Settings, newest first.

Prepend an entry with each release. Keep the previous entry for people
who skipped it. Use local links so the card works on an offline server.
"""

HIGHLIGHTS = (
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
