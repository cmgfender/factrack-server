"""Near lines are the fallback when another release words a note's own line differently. A fitter never tries a
one-word line (SPEC 6.3), and a line said again nearby can't pin a moment, so the server never writes those."""

from factrack.srt import Cue
from factrack.track import near_lines


def cues(*lines):
    return [Cue(k + 1, t * 1000, t * 1000 + 900, text) for k, (t, text) in enumerate(lines)]


def test_near_lines_are_the_closest_lines_a_fitter_will_trust():
    # The Office, "Christmas Party": the lines around the note were "Ryan." and "No!", and "No!" matched a "No."
    # 210 s earlier on another release, putting the note on the wrong scene.
    c = cues((260, "No."), (462, "Ho ho, wow, geez."), (469, "Ryan."), (470, "No!"), (476, "Whoa. Video iPod."),
             (478, "Yeah, Ryan."), (479, "Somebody really got carried away."))
    assert near_lines(c[4], c) == [{"text": "Ho ho, wow, geez.", "cue_start_ms": 462000},
                                   {"text": "Yeah, Ryan.", "cue_start_ms": 478000}]


def test_a_line_said_again_nearby_is_not_a_near_line():
    c = cues((10, "Merry Christmas, everybody."), (20, "Open it."), (30, "I love it."),
             (40, "Merry Christmas, everybody."))
    assert near_lines(c[2], c) == [{"text": "Open it.", "cue_start_ms": 20000}]


def test_no_near_line_when_nothing_close_is_usable():
    c = cues((10, "No."), (11, "Yes!"), (12, "Wait."), (13, "Hey."), (14, "The lamp is out again."))
    assert near_lines(c[4], c) == []
