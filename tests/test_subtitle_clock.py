"""Different subtitle languages, independent credit rolls and real frame rate conversions."""
import copy

import pytest

from factrack import client

MARKS = [112900, 210213, 456010, 728003, 818980, 1255484, 1600074, 2094014, 3345813, 5537892, 7643901, 8391020]


def sample(speed=1., offset=-354):
    notes, cues = [], []
    for i, ref in enumerate(MARKS):
        notes.append({"id": str(i), "text": "A fact", "start_ms": ref, "duration_ms": 7100,
                      "anchor": {"cue_start_ms": ref, "text": "A reference in English"}})
        at = int(ref * speed) + offset
        cues.append({"start_ms": at, "end_ms": at + 2100, "text": "ترجمة الفيلم"})
    cues.append({"start_ms": 9115158, "end_ms": 9116158, "text": "Credits"})
    return {"reference": {"runtime_ms": 8665810}, "notes": notes}, cues


@pytest.mark.parametrize("speed", client.SPEEDS)
def test_translated_cues_survive_merge_then_fit(speed):
    track, cues = sample(speed)
    saved = copy.deepcopy(track)
    own = {"reference": {"runtime_ms": cues[-1]["end_ms"]}, "notes": []}
    fitted, stats = client.sync(track, cues)
    assert stats["anchored"] == 0 and stats["timing_matches"] == len(MARKS)
    assert stats["speed"] == round(speed, 4)
    merged = client.merge_bundles(own, track, cues)
    second, stats = client.sync(merged, cues)
    for output in [fitted, merged, second]:
        assert [n["start_ms"] for n in output["notes"]] == [c["start_ms"] for c in cues[:-1]]
        assert output["notes"][5]["duration_ms"] == int(7100 * speed)
    assert stats["speed"] == 1 and track == saved


@pytest.mark.parametrize("ratio", [25025/24000, 24000/25025])
def test_last_subtitle_does_not_prove_a_speed_change(ratio):
    track, cues = sample()
    cues[-1]["end_ms"] = int(track["reference"]["runtime_ms"] * ratio)
    for sparse in [[], cues[:2] + cues[-1:], [cues[0]] * 30 + cues[-1:]]:
        fitted, stats = client.sync(track, sparse)
        assert not stats.get("timing_matches") and stats["speed"] == 1
        assert [n["start_ms"] for n in fitted["notes"]] == MARKS


def test_ambiguous_clocks_or_a_single_scene_cannot_retime_the_movie():
    track, cues = sample(1)
    ambiguous = cues[:-1] + sample(25025/24000)[1]
    for group in [ambiguous, cues]:
        if group is cues:
            track["notes"][0]["anchor"]["near"] = [n["anchor"] for n in track["notes"][1:]]
            track["notes"] = track["notes"][:1]
        _, stats = client.sync(track, group)
        assert not stats.get("timing_matches") and stats["speed"] == 1


def test_distant_outlier_cannot_move_a_note_to_another_scene():
    track, cues = sample()
    cues[3]["start_ms"] += 1700
    track["notes"][5]["start_ms"] += 200   # the note intentionally follows its line
    fitted, stats = client.sync(track, cues)
    assert stats["timing_matches"] == len(MARKS) - 1
    assert fitted["notes"][3]["start_ms"] == MARKS[3] - 354
    assert fitted["notes"][5]["start_ms"] == 1255330
