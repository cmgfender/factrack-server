import json
from pathlib import Path

import pytest

from factrack.render import to_srt
from factrack.srt import parse_srt
from factrack.validate import validate_track

VECTORS = sorted((Path(__file__).parent / "vectors").glob("*.json"))


@pytest.mark.parametrize("vec", VECTORS, ids=lambda p: p.stem)
def test_matches_spec_vectors(vec):
    track = json.loads(vec.read_text(encoding="utf-8"))
    assert validate_track(track) == []
    assert to_srt(track) == vec.with_suffix(".srt").read_bytes().decode("utf-8")


def test_pages_cover_the_whole_duration():
    track = json.loads((Path(__file__).parent / "vectors" / "02-paging.json").read_text(encoding="utf-8"))
    cues = parse_srt(to_srt(track))
    n = track["notes"][0]
    assert cues[0].start_ms == n["start_ms"] and cues[-1].end_ms == n["start_ms"] + n["duration_ms"]
    assert all(a.end_ms == b.start_ms for a, b in zip(cues, cues[1:]))
    assert all(len(line) <= 42 for c in to_srt(track).split("\n\n") for line in c.split("\n")[2:])


def test_position_top():
    track = json.loads(VECTORS[0].read_text(encoding="utf-8"))
    assert "{\\an8}" in to_srt(track, position_top=True)


def test_combined_track_shows_both_and_never_overlaps():
    import time
    from factrack.render import to_combined_srt
    track = json.loads(VECTORS[0].read_text(encoding="utf-8"))  # one note 61.0-69.0 s
    dialogue = [(i * 2500, i * 2500 + 2000, f"Line {i}\nsecond row {i}") for i in range(3000)]  # a dense 2-hour film
    t0 = time.time()
    out = to_combined_srt(track, dialogue)
    assert time.time() - t0 < 5
    cues = parse_srt(out)
    assert all(a.end_ms <= b.start_ms for a, b in zip(cues, cues[1:]))
    during = [c for c in cues if 61000 <= c.start_ms < 69000]
    assert during and all(c.text.startswith("<i>") or "ⓘ" in c.text for c in during)
    assert any("Line 24" in c.text and "lighthouse" in c.text for c in during)
    assert "second row 24" in out and "Line 24\nsecond row 24" in out  # original line breaks kept


def test_combined_overlap_uses_input_order_and_coalesces_adjacent_lines():
    from factrack.render import to_combined_srt

    # Two simultaneous lines, an older line listed later and a back-to-back repeat.
    dialogue = [(2000, 3000, "A"), (2000, 3000, "B"), (1000, 5000, "C"),
                (5000, 6000, "C"), (8000, 8500, "C")]
    cues = parse_srt(to_combined_srt({"notes": []}, dialogue))
    assert [(c.start_ms, c.end_ms, c.text) for c in cues] == [
        (1000, 2000, "C"), (2000, 3000, "A B C"), (3000, 6000, "C"), (8000, 8500, "C")]
