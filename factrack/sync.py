"""Line a shared track up with your copy of the film using its dialogue anchors.

The rules (and the code) are the Factrack reference library's, vendored in client.py, so the server fits
notes exactly like every player app does. Different copies drift: an extra studio logo shifts everything, an
extended cut adds scenes, PAL speed-up runs 4% fast. Each note carries the subtitle line spoken at its moment
(plus the lines around it); a note whose line can't be found borrows its neighbours' shift only when they agree,
otherwise it is hidden rather than shown on the wrong scene.
"""

from __future__ import annotations

from . import client
from .srt import Cue


def sync_track(track: dict, cues: list[Cue]) -> tuple[dict, dict]:
    """Return (retimed track, stats). The input track is not modified."""
    return client.sync(track, [{"start_ms": c.start_ms, "end_ms": c.end_ms, "text": c.text,
                                "lines": list(c.lines) or [c.text]} for c in cues])
