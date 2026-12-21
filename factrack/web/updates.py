"""Short, user-facing highlights for Settings, newest first.

Prepend an entry with each release. Keep the previous entry for people
who skipped it. Use local links so the card works on an offline server.
"""

HIGHLIGHTS = (
    ("0.5.1", (
        ("Faster Library.", "Search while titles load, even on your first visit.", "/"),
        ("Translated subtitles.", "Facts stay closer to the right scene when names repeat.", None),
        ("Now playing.", "The countdown follows your playback speed. Pause to see when the next fact appears.", "/now"),
    )),
    ("0.5.0", (
        ("Community matches.", "See which titles have notes, which you can add and which are ready to watch.", "/"),
    )),
)
