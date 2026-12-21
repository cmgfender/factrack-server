"""Short, user-facing highlights for Settings, newest first.

Prepend an entry with each release. Keep the previous entry for people
who skipped it. Use local links so the card works on an offline server.
"""

HIGHLIGHTS = (
    ("0.5.1", (
        ("Search the Library sooner.",
         "Start typing while titles load. If the connection drops, Factrack retries and keeps your search.", "/"),
        ("Better timing with translated subtitles.",
         "A character’s name in another scene is less likely to move or hide a fact.", None),
        ("Now playing follows your speed.",
         "The countdown adjusts to your playback speed. Pause to see the timestamp of the next fact.", "/now"),
    )),
    ("0.5.0", (
        ("Find community notes.",
         "Choose Community matches to see which titles have notes, then Available to add to find new ones. "
         "Ready to watch shows what you already have.", "/"),
    )),
)
